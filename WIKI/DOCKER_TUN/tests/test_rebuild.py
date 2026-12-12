"""Rehearse rebuild.sh without a Docker daemon: containers and images are records in a JSON file."""

import ast
import base64
from concurrent.futures import ThreadPoolExecutor
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pty
import re
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest


SOURCE = Path(__file__).resolve().parents[1]
REPO = 'ubuntu22-dev-env-tun'
OLD_IMAGE = 'sha256:' + 'c' * 64
INSTALLED = {
    'entrypoint.sh': '/usr/local/sbin/docker-tun-entrypoint',
    'status.py': '/usr/local/bin/docker-tun-status',
    'config.py': '/usr/local/lib/docker-tun/config.py',
    'policy.py': '/usr/local/lib/docker-tun/policy.py',
    'sing-box.json': '/etc/sing-box/docker-tun.json',
}
# How docwork.sh made the live container, in both spellings of an option that the CLI takes.
DOCWORK = ['--network', 'bridge', '--dns', '8.8.8.8', '--device=/dev/net/tun', '--cap-add=NET_ADMIN',
           '--sysctl', 'net.ipv6.conf.all.disable_ipv6=1', '--sysctl', 'net.ipv6.conf.default.disable_ipv6=1',
           '--init', '-p', '16798:22', '-v', '/home/dev:/home/dev', '--restart', 'always']
FAKE_DOCKER = r'''#!INTERPRETER
import atexit, base64, copy, fcntl, hashlib, json, os, signal, sys, time
from pathlib import Path

args = sys.argv[1:]
root = Path(os.environ['FAKE_STATE'])
with (root / 'calls').open('a') as log:
    print(json.dumps(args), file=log)
number = len((root / 'calls').read_text().splitlines()) - 1


def interrupt(group=False, number=signal.SIGTERM):
    pid = root / 'pid'
    deadline = time.monotonic() + 30
    while not pid.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    if group:           # as a Ctrl-C in its terminal: everything in the script's process group
        os.killpg(os.getpgid(int(pid.read_text())), signal.SIGINT)
    else:
        os.kill(int(pid.read_text()), number)


# Calls, counted from 0, that fail without doing anything ("3 fail"), that fail after doing their work as a client
# does that gives up while the daemon carries on ("3 late"), after which the script gets a SIGTERM ("3 signal") or
# its process group a SIGINT ("3 ctrl-c"), or during which its process group gets a SIGINT ("3 ctrl-c-during"): a
# client in that group ends there, before it has done anything.
faults = dict(item.split() for item in os.environ.get('FAULT', '').split(',') if item.strip())
kind = faults.get(str(number))
if kind == 'signal':
    atexit.register(interrupt)
elif kind == 'ctrl-c':
    atexit.register(interrupt, True)
elif kind == 'kill':                    # kill -9, or the machine going down: nothing of the script runs on
    atexit.register(interrupt, False, signal.SIGKILL)
elif kind == 'ctrl-c-during':
    # The docker CLI is a Go program; one that asks for SIGINT (os/signal.Notify) gets it even where it was started
    # with the signal ignored, as the script ignores it at times.
    signal.signal(signal.SIGINT, signal.default_int_handler)
    interrupt(True)
    time.sleep(1)
elif kind == 'fail':
    sys.exit('planned failure of ' + args[0])
# Further failures by kind: "start 1" fails the second start.
for plan in os.environ.get('FAIL', '').split(','):
    verb, _, count = plan.partition(' ')
    if verb and args[0] == verb:
        seen = [json.loads(line)[0] for line in (root / 'calls').read_text().splitlines()].count(verb) - 1
        if str(seen) in count.split('+'):
            sys.exit('planned failure of {} {}'.format(verb, seen))


kept_open = []


def daemon(holding=None):
    """Fork. The child carries on with the request in a session of its own, as dockerd does without its client."""
    child = os.fork()
    if child:
        return child
    os.setsid()
    os.closerange(3, 1024)
    signal.signal(signal.SIGPIPE, signal.SIG_IGN)
    for path, mode in ((root / 'daemon.lock', fcntl.LOCK_SH), (holding, fcntl.LOCK_EX)):
        if path:
            handle = open(str(path), 'a')
            fcntl.flock(handle, mode)
            kept_open.append(handle)            # held until this process ends
    return 0


def alive(pid):
    try:
        return Path('/proc/{}/stat'.format(pid)).read_text().rsplit(')', 1)[1].split()[0] != 'Z'
    except (OSError, IndexError):
        return False


if args[0] == 'start' and os.environ.get('SLOW_START'):
    # A start that takes a moment, and that goes on when its client is killed meanwhile. Like dockerd, which holds
    # the container while it starts it, a stop waits for it.
    child = daemon(root / ('starting-' + args[1]))
    if child:
        _, status = os.waitpid(child, 0)
        sys.exit(status >> 8)
    (root / 'in-flight').write_text(' '.join(args))
    time.sleep(float(os.environ['SLOW_START']))


def detached(verb):
    """With SLOW_VERB=verb: a commit or an import that goes on without its client, and that ends, and is tagged,
    when the test says so."""
    if os.environ.get('SLOW_VERB') != verb:
        return
    client = os.getpid()
    child = daemon()
    if child:
        _, status = os.waitpid(child, 0)
        sys.exit(status >> 8)
    (root / 'slow-client').write_text(str(client))
    deadline = time.monotonic() + 60
    while not (root / 'slow-go').exists() and time.monotonic() < deadline:
        time.sleep(0.01)


if args[0] == 'commit':
    detached('commit')
if args[0] == 'stop':
    stopping, release = root / ('stopping-' + args[1]), root / ('release-' + args[1])
    stops = [json.loads(line)[0] for line in (root / 'calls').read_text().splitlines()].count('stop') - 1
    if os.environ.get('STOP_DETACH') == str(stops):
        # The client gives up on a stop that the daemon carries through later: once another stop comes to wait
        # for it, or after a while, as with a container slow to stop.
        if daemon(stopping):
            while not (root / 'stop-under-way').exists():
                time.sleep(0.01)
            sys.exit('error during connect: context deadline exceeded')
        if release.exists():
            release.unlink()
        (root / 'stop-under-way').write_text(args[1])
        deadline = time.monotonic() + 20
        while not release.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
    else:
        release.touch()
        for path in (stopping, root / ('starting-' + args[1])):      # a stop waits for what is under way
            waiting = open(str(path), 'a')
            fcntl.flock(waiting, fcntl.LOCK_EX)

INSTALLED = INSTALLED_PATHS
EPOCH = EPOCH_BASE
COPIES = {'bin/sing-box': '/usr/local/bin/sing-box', 'sing-box.json': INSTALLED['sing-box.json'],
          'entrypoint.sh': INSTALLED['entrypoint.sh'], 'status.py': INSTALLED['status.py'],
          'config.py': INSTALLED['config.py'], 'policy.py': INSTALLED['policy.py']}
# What docker create takes from the image (merge in moby's daemon/commit.go); the rest comes from its options.
MERGED = ('User', 'ExposedPorts', 'Env', 'Labels', 'Entrypoint', 'Cmd', 'Healthcheck', 'WorkingDir', 'Volumes',
          'StopSignal')
# What the find of rebuild.sh leaves out.
SKIPPED = ('/proc/', '/sys/', '/dev/', '/run/', '/tmp/', '/var/tmp/', '/var/log/', '/var/cache/')
DEFAULT_HOST = {
    'AutoRemove': False, 'Binds': None, 'CapAdd': None, 'CapDrop': None, 'Cgroup': '', 'CgroupParent': '',
    'CgroupnsMode': 'host', 'ConsoleSize': [0, 0], 'ContainerIDFile': '', 'CpuShares': 0, 'Devices': [],
    'Dns': [], 'DnsOptions': [], 'DnsSearch': [], 'ExtraHosts': None, 'GroupAdd': None, 'Init': None,
    'IpcMode': 'private', 'Isolation': '', 'Links': None, 'LogConfig': {'Config': {}, 'Type': 'json-file'},
    'MaskedPaths': ['/proc/asound', '/proc/acpi'], 'Memory': 0, 'NetworkMode': 'default', 'OomScoreAdj': 0,
    'PidMode': '', 'PortBindings': {}, 'Privileged': False, 'PublishAllPorts': False, 'ReadonlyPaths': ['/proc/bus'],
    'ReadonlyRootfs': False, 'RestartPolicy': {'MaximumRetryCount': 0, 'Name': 'no'}, 'Runtime': 'runc',
    'SecurityOpt': None, 'ShmSize': 67108864, 'Sysctls': None, 'UTSMode': '', 'UsernsMode': '',
    'VolumeDriver': '', 'VolumesFrom': None,
}

stdin = sys.stdin.read() if args[0] == 'import' else ''     # before the lock, which the export holds
if args[0] == 'import':
    detached('import')
lock = open(str(root / 'state.lock'), 'w')
fcntl.flock(lock, fcntl.LOCK_EX)
state = json.loads((root / 'state.json').read_text())
error = None


def save():
    (root / 'state.json').write_text(json.dumps(state, indent=1, sort_keys=True))


def now():
    """The rehearsal's clock, in seconds since the epoch: the fake date moves it one second a call."""
    clock = root / 'clock'
    return EPOCH + (int(clock.read_text()) if clock.exists() else 0)


def new_id():
    state['serial'] += 1
    return hashlib.sha256(str(state['serial']).encode()).hexdigest()


def container(ref, missing='Error: No such container: '):
    for box in state['containers']:
        if ref in (box['Id'], box['Name'], box['Name'][1:]) or len(ref) >= 6 and box['Id'].startswith(ref):
            return box
    sys.exit(missing + ref)


def image(ref):
    for item in state['images']:
        if ref == item['Id'] or ref in item['RepoTags'] or len(ref) >= 6 and item['Id'][7:].startswith(ref):
            return item
    sys.exit('Error: No such image: ' + ref)


def add_image(files, config, attrs, tags, layers):
    for item in state['images']:
        item['RepoTags'] = [tag for tag in item['RepoTags'] if tag not in tags]
    item = {'Id': 'sha256:' + new_id(), 'RepoTags': list(tags), 'Config': config, 'files': files, 'attrs': attrs,
            'layers': layers, 'Created': time.strftime('%Y-%m-%dT%H:%M:%S.123456789Z', time.gmtime(now()))}
    state['images'].append(item)
    return item


def data(files, path):
    return base64.b64decode(files[path]) if path in files else None


def facts(files, attrs):
    """What rebuild.sh's facts script reports, worked out from the records of the files."""
    def digest(*patterns):
        paths = []
        for pattern in patterns:
            if pattern.endswith('/*'):
                paths += sorted(path for path in files if path.rpartition('/')[0] == pattern[:-2])
            elif pattern in files:
                paths.append(pattern)
        return hashlib.sha256(b''.join(data(files, path) for path in paths)).hexdigest()
    out = ['key ' + data(files, path).decode().rstrip('\n') for path in sorted(files)
           if path.startswith('/etc/ssh/ssh_host_') and path.endswith('_key.pub')]
    out += ['accounts ' + digest('/etc/passwd', '/etc/shadow', '/etc/group', '/etc/gshadow'),
            'sudo ' + digest('/etc/sudoers', '/etc/sudoers.d/*'),
            'sshd ' + digest('/etc/ssh/sshd_config', '/etc/ssh/sshd_config.d/*'),
            'cron ' + digest('/etc/crontab', '/etc/cron.d/*', '/var/spool/cron/crontabs/*'),
            'packages ' + digest('/var/lib/dpkg/status'),
            'proxy ' + digest(INSTALLED['sing-box.json']), 'core ' + digest('/usr/local/bin/sing-box'),
            'tmp ' + attrs.get('tmp', '1777'), 'ping ' + attrs.get('ping', '')]
    return ''.join(line + '\n' for line in out)


def fingerprint(files):
    return ''.join('{} {}\n'.format(hashlib.sha256(data(files, path)).hexdigest()[:12], name)
                   for name, path in INSTALLED.items())


def options(items, flags, switches=()):
    """Docker CLI options before the first operand: ({flag: [values]}, rest)."""
    found, index = {}, 0
    while index < len(items) and items[index].startswith('-') and items[index] != '-':
        flag, equals, value = items[index].partition('=')
        if flag in switches:
            found.setdefault(flag, []).append(value != 'false' if equals else True)
            index += 1
            continue
        if flag not in flags:
            sys.exit('fake docker does not know the option ' + flag)
        if not equals:
            index += 1
            value = items[index]
        found.setdefault(flags[flag], []).append(value)
        index += 1
    return found, items[index:]


def publish(spec, host, config):
    parts = spec.rsplit(':', 2) if not spec.startswith('[') else None
    if spec.startswith('['):
        address, rest = spec[1:].split(']:', 1)
        number, port = rest.split(':', 1)
    elif len(parts) == 3:
        address, number, port = parts
    elif len(parts) == 2:
        address, (number, port) = '', parts
    else:
        address, number, port = '', '', spec
    if '/' not in port:
        port += '/tcp'
    host['PortBindings'].setdefault(port, []).append({'HostIp': address, 'HostPort': number})
    config['ExposedPorts'] = dict(config.get('ExposedPorts') or {}, **{port: {}})


CREATE = {'--name': 'name', '--restart': 'restart', '--network': 'network', '--network-alias': 'network_alias',
          '--dns': 'dns', '--dns-option': 'dnsopt',
          '--dns-search': 'dnssearch', '--add-host': 'host', '--cap-add': 'capadd', '--cap-drop': 'capdrop',
          '--security-opt': 'secopt', '--volume': 'volume', '-v': 'volume', '--device': 'device', '--sysctl': 'sysctl',
          '--publish': 'publish', '-p': 'publish', '--log-driver': 'logdriver', '--log-opt': 'logopt', '--ipc': 'ipc',
          '--cgroupns': 'cgroupns', '--pid': 'pid', '--uts': 'uts', '--userns': 'userns', '--runtime': 'runtime',
          '--shm-size': 'shm', '--hostname': 'hostname', '--domainname': 'domainname', '--stop-timeout': 'stoptimeout'}
SWITCHES = {'--init': 'Init', '--privileged': 'Privileged', '--publish-all': 'PublishAllPorts',
            '--read-only': 'ReadonlyRootfs', '--tty': None, '--interactive': None}


def create(items):
    found, rest = options(items, CREATE, SWITCHES)
    source = image(rest[0])
    name = found['name'][-1]
    if any(box['Name'] == '/' + name for box in state['containers']):
        sys.exit('Error response from daemon: Conflict. The container name "/{}" is already in use'.format(name))
    ident = new_id()
    host = copy.deepcopy(DEFAULT_HOST)
    config = {key: copy.deepcopy(source['Config'].get(key)) for key in MERGED}
    if rest[1:]:
        config['Cmd'] = rest[1:]
    config.update(Hostname=found.get('hostname', [ident[:12]])[-1], Domainname=found.get('domainname', [''])[-1],
                  Image=rest[0], AttachStdin=False, AttachStdout=True, AttachStderr=True,
                  Tty=found.get('--tty', [False])[-1], OpenStdin=found.get('--interactive', [False])[-1],
                  StdinOnce=False)
    if 'stoptimeout' in found:
        config['StopTimeout'] = int(found['stoptimeout'][-1])
    restart, _, retries = found.get('restart', ['no'])[-1].partition(':')
    host['RestartPolicy'] = {'Name': restart, 'MaximumRetryCount': int(retries or 0)}
    if 'network' in found:
        host['NetworkMode'] = found['network'][-1]
    for key, field in (('dns', 'Dns'), ('dnsopt', 'DnsOptions'), ('dnssearch', 'DnsSearch'), ('host', 'ExtraHosts'),
                       ('capadd', 'CapAdd'), ('capdrop', 'CapDrop'), ('secopt', 'SecurityOpt'), ('volume', 'Binds')):
        if key in found:
            host[field] = list(found[key])
    for spec in found.get('device', []):
        parts = spec.split(':')
        host['Devices'].append({'PathOnHost': parts[0], 'PathInContainer': parts[1] if len(parts) > 1 else parts[0],
                                'CgroupPermissions': parts[2] if len(parts) > 2 else 'rwm'})
    for spec in found.get('sysctl', []):
        key, _, value = spec.partition('=')
        host['Sysctls'] = dict(host['Sysctls'] or {}, **{key: value})
    for spec in found.get('publish', []):
        publish(spec, host, config)
    if 'logdriver' in found:
        host['LogConfig'] = {'Type': found['logdriver'][-1], 'Config': {}}
    for spec in found.get('logopt', []):
        key, _, value = spec.partition('=')
        host['LogConfig']['Config'][key] = value
    for key, field in (('ipc', 'IpcMode'), ('cgroupns', 'CgroupnsMode'), ('pid', 'PidMode'), ('uts', 'UTSMode'),
                       ('userns', 'UsernsMode'), ('runtime', 'Runtime')):
        if key in found:
            host[field] = found[key][-1]
    if 'shm' in found:
        host['ShmSize'] = int(found['shm'][-1])
    for flag, field in SWITCHES.items():
        if field and flag in found:
            host[field] = found[flag][-1]
    mounts = []
    for bind in host['Binds'] or []:
        parts = bind.split(':')
        named = not parts[0].startswith('/')
        mounts.append({'Type': 'volume' if named else 'bind', 'Name': parts[0] if named else None,
                       'Source': '/var/lib/docker/volumes/{}/_data'.format(parts[0]) if named else parts[0],
                       'Destination': parts[1], 'Mode': parts[2] if len(parts) > 2 else '',
                       'RW': 'ro' not in parts[2:], 'Propagation': 'rprivate'})
    network = 'bridge' if host['NetworkMode'] == 'default' else host['NetworkMode']
    box = {'Id': ident, 'Name': '/' + name, 'Image': source['Id'], 'Created': ident,
           'State': {'Running': False, 'Status': 'created', 'StartedAt': '0001-01-01T00:00:00Z',
                     'FinishedAt': '0001-01-01T00:00:00Z'},
           'HostConfig': host, 'Config': config, 'Mounts': mounts,
           'NetworkSettings': {'Networks': {network: {'IPAMConfig': None, 'IPAddress': '',
                                                       'Aliases': [name, *found.get('network_alias', [])]}}},
           'files': copy.deepcopy(source['files']), 'attrs': copy.deepcopy(source['attrs'])}
    state['containers'].append(box)
    return box


def ports(box):
    return {binding['HostPort'] for bindings in (box['HostConfig']['PortBindings'] or {}).values()
            for binding in bindings if binding['HostPort']}


def unquote(text):
    """The double-quoted string at the start of text, with its backslash escapes undone, and what follows it."""
    assert text[:1] == '"', text
    value, index = '', 1
    while text[index] != '"':
        if text[index] == '\\':
            index += 1
        value += text[index]
        index += 1
    return value, text[index + 1:]


def public(box, size=False):
    out = {key: value for key, value in box.items() if key not in ('files', 'attrs')}
    if size:
        out.update(SizeRw=box['attrs'].get('size_rw', 4096), SizeRootFs=box['attrs'].get('size_rootfs', 8192))
    return out


verb = args[0]
if verb == 'info':
    if args[1:] == ['-f', '{{.DockerRootDir}}']:
        (root / 'docker-root').mkdir(exist_ok=True)
        print(root / 'docker-root')
elif verb == 'container' and args[1] == 'inspect':
    found, rest = options(args[2:], {}, ('--size', '--'))
    print(json.dumps([public(container(rest[0]), '--size' in found)]))
elif verb == 'image' and args[1] == 'inspect':
    item = image(args[-1])
    print(json.dumps([{'Id': item['Id'], 'RepoTags': item['RepoTags'], 'Config': item['Config'],
                       'Created': item.get('Created', '2026-11-30T12:00:00.123456789Z'),
                       'RootFS': {'Type': 'layers', 'Layers': ['sha256:{:064x}'.format(n) for n in range(item['layers'])]}}]))
elif verb == 'image' and args[1] == 'ls':
    found, rest = options(args[2:], {'--format': 'format'}, ('--',))
    assert found['format'] == ['{{.Repository}}:{{.Tag}}'], found
    for item in state['images']:
        for tag in item['RepoTags']:
            if tag.partition(':')[0] == rest[0]:
                print(tag)
elif verb == 'ps':
    found, rest = options(args[1:], {'--format': 'format'}, ('-a',))
    assert found['format'] == ['{{.Names}}'] and not rest, found
    for box in state['containers']:
        print(box['Name'][1:])
elif verb == 'image' and args[1] == 'rm':
    refused = []
    for ref in args[2:]:
        item = next((item for item in state['images'] if ref in item['RepoTags']), None)
        used = item is not None and any(box['Image'] == item['Id'] for box in state['containers'])
        if item is None or item['RepoTags'] == [ref] and used:     # Docker keeps the last name of an image in use
            refused.append(ref)
            continue
        item['RepoTags'].remove(ref)
        if not item['RepoTags'] and not used:
            state['images'].remove(item)
    if refused:
        error = 'Error response from daemon: conflict: unable to remove ' + ' '.join(refused)
elif verb == 'tag':
    item = image(args[1])
    for other in state['images']:
        other['RepoTags'] = [tag for tag in other['RepoTags'] if tag != args[2]]
    item['RepoTags'].append(args[2])
elif verb == 'exec':
    box = container(args[1])
    command = args[2:]
    if not box['State']['Running']:
        sys.exit('Error response from daemon: container {} is not running'.format(box['Id']))
    if command == ['docker-tun-status']:
        if box['attrs'].get('dies'):            # the core fails and takes the container down with it
            box['State'].update(Running=False, Status='exited',
                                FinishedAt=time.strftime('%Y-%m-%dT%H:%M:%S.123456789Z', time.gmtime(now())))
            save()
            print('[FAIL] 核心进程：已退出')
            sys.exit(1)
        if box['attrs'].get('warmup'):          # just started: the entrypoint has not brought up the core yet
            box['attrs']['warmup'] -= 1
            save()
            print('[FAIL] 核心进程：还在启动')
            sys.exit(1)
        print('[PASS] fake status of ' + box['Name'])
        sys.exit(box['attrs'].get('status', 0))
    elif command == ['docker-tun-status', '--fingerprint']:
        sys.stdout.write(fingerprint(box['files']))
    elif command[:3] == ['python3', '-I', '-c'] and 'listxattr' in command[3] and command[4:] == ['/']:
        sys.stdout.write(box['attrs'].get('xattrs', ''))
    elif command[:1] == ['sha256sum']:
        print('{}  {}'.format(hashlib.sha256(data(box['files'], command[1])).hexdigest(), command[1]))
    elif command[:2] == ['/bin/sh', '-c'] and command[2].startswith('{ find / '):
        since = int(command[4])
        if not EPOCH <= since <= now():
            sys.exit('find: invalid argument for -newerct: @' + command[4])
        listed = sorted(path for path, when in box['attrs'].get('changed', {}).items()
                        if when > since and not path.startswith(SKIPPED))
        if os.environ.get('CHANGE_DURING_LISTING'):     # a colleague at work where find has already been
            path = os.environ['CHANGE_DURING_LISTING']
            box['files'][path] = base64.b64encode(b'changed during the listing\n').decode()
            box['attrs'].setdefault('changed', {})[path] = now()
            save()
        print(*listed, sep='\n') if listed else None
        if os.environ.get('FIND_TRUNCATED'):            # output cut short that the client does not notice
            sys.exit(0)
        if os.environ.get('FIND_ERRORS'):
            print('#incomplete')
        print('#end')
    elif command[:2] == ['/bin/sh', '-c']:
        sys.stdout.write(facts(box['files'], box['attrs']))
    else:
        sys.exit('fake docker: unexpected exec ' + repr(command))
elif verb == 'cp':
    ref, _, inner = args[1].partition(':')
    content = data(container(ref)['files'], inner)
    if content is None:
        sys.exit('Error: Could not find the file {} in container {}'.format(inner, ref))
    Path(args[2]).write_bytes(content)
elif verb == 'commit':
    box = container(args[1])
    config = {key: value for key, value in box['Config'].items()
              if key not in ('Hostname', 'Domainname', 'Image', 'AttachStdin', 'AttachStdout', 'AttachStderr')}
    attrs = {key: value for key, value in box['attrs'].items() if key not in ('changed', 'starts', 'warmup')}
    if image(box['Image'])['layers'] >= 125:
        sys.exit('Error response from daemon: max depth exceeded')
    item = add_image(copy.deepcopy(box['files']), config, copy.deepcopy(attrs), [args[2]],
                     image(box['Image'])['layers'] + 1)
    if os.environ.get('CHANGE_AFTER_COMMIT'):           # a colleague at work while the image is built and tested
        box['files'][os.environ['CHANGE_AFTER_COMMIT']] = base64.b64encode(b'changed\n').decode()
        box['attrs'].setdefault('changed', {})[os.environ['CHANGE_AFTER_COMMIT']] = now()
    print(item['Id'])
elif verb == 'run':
    found, rest = options(args[1:], {'--name': 'name', '--network': 'network', '--entrypoint': 'entrypoint'},
                          ('--rm', '--no-healthcheck'))
    item, command = image(rest[0]), rest[1:]
    entry = found['entrypoint'][-1]
    if entry == '/bin/sh' and command[:1] == ['-ec'] and 'find /tmp' in command[1]:
        box = create(['--name', found['name'][-1], '--network', 'none', rest[0]])
        box['files'] = {path: value for path, value in box['files'].items() if not path.startswith('/tmp/')}
        box['State']['Status'] = 'exited'
    elif entry == '/bin/sh' and command[:1] == ['-c']:
        sys.stdout.write(facts(item['files'], item['attrs']))
    elif entry == INSTALLED['status.py'] and command == ['--fingerprint']:
        sys.stdout.write(fingerprint(item['files']))
    elif entry == '/usr/bin/sha256sum':
        print('{}  {}'.format(hashlib.sha256(data(item['files'], command[0])).hexdigest(), command[0]))
    else:
        sys.exit('fake docker: unexpected run ' + repr(args))
elif verb == 'build':
    found, rest = options(args[1:], {'--build-arg': 'arg', '--iidfile': 'iid', '-t': 'tag'})
    if os.environ.get('FAIL_BUILD'):
        sys.exit('build failed')
    base = image(dict(arg.split('=', 1) for arg in found['arg'])['BASE_IMAGE'])
    context = Path(rest[0])
    files = copy.deepcopy(base['files'])
    for name, path in COPIES.items():
        files[path] = base64.b64encode((context / name).read_bytes()).decode()
    config = copy.deepcopy(base['Config'])
    if config.get('Cmd'):                       # ENTRYPOINT in a Dockerfile drops an inherited CMD
        config['Cmd'] = None
    config.update(User='root', Entrypoint=['/usr/local/sbin/docker-tun-entrypoint'],
                  Healthcheck={'Test': ['CMD', '/usr/local/bin/docker-tun-status', '--local']})
    attrs = dict(base['attrs'], status=int(os.environ.get('NEW_STATUS', '0')))
    if base['layers'] + 6 > 125:
        sys.exit('failed to register layer: max depth exceeded')
    item = add_image(files, config, attrs, found['tag'], base['layers'] + 6)
    Path(found['iid'][-1]).write_text(item['Id'])
elif verb == 'rename':
    box = container(args[1])
    if box['Name'] == '/' + args[2]:
        sys.exit('Error response from daemon: Renaming a container with the same name as its current name')
    if any(other['Name'] == '/' + args[2] for other in state['containers']):
        sys.exit('Error response from daemon: Conflict. The name "/{}" is already in use'.format(args[2]))
    old_name = box['Name'].lstrip('/')
    box['Name'] = '/' + args[2]
    for endpoint in (box.get('NetworkSettings') or {}).get('Networks', {}).values():
        endpoint['Aliases'] = [args[2] if alias == old_name else alias
                               for alias in endpoint.get('Aliases') or []]
elif verb == 'create':
    print(create(args[1:])['Id'])
elif verb == 'update':
    restart, _, retries = args[1].split('=', 1)[1].partition(':')
    container(args[2])['HostConfig']['RestartPolicy'] = {'Name': restart, 'MaximumRetryCount': int(retries or 0)}
elif verb == 'stop':
    box = container(args[1])
    if box['State']['Running']:
        box['State'].update(Running=False, Status='exited',
                            FinishedAt=time.strftime('%Y-%m-%dT%H:%M:%S.123456789Z', time.gmtime(now())))
    for network in box['NetworkSettings']['Networks'].values():
        network['IPAddress'] = ''
elif verb == 'start':
    box = container(args[1])
    if not box['State']['Running']:
        taken = set().union(*(ports(other) for other in state['containers'] if other['State']['Running']))
        if ports(box) & taken:
            sys.exit('Error response from daemon: port is already allocated')
        box['State'].update(Running=True, Status='running',
                            StartedAt=time.strftime('%Y-%m-%dT%H:%M:%S.123456789Z', time.gmtime(now())))
        box['attrs']['starts'] = box['attrs'].get('starts', 0) + 1
        if not os.environ.get('NO_WARMUP'):
            box['attrs']['warmup'] = 2
        for network in box['NetworkSettings']['Networks'].values():
            network['IPAddress'] = '172.17.{}.{}'.format(int(box['Id'][:2], 16), int(box['Id'][2:4], 16) or 1)
elif verb == 'rm':
    box = container(args[-1])
    if box['State']['Running'] and '-f' not in args:
        sys.exit('Error response from daemon: You cannot remove a running container')
    state['containers'].remove(box)
elif verb == 'logs':
    print('fake log of ' + container(args[-1])['Name'])
elif verb == 'export':
    box = container(args[1])
    print(json.dumps({'files': box['files'], 'attrs': {key: value for key, value in box['attrs'].items()
                                                         if key != 'changed'}}))
elif verb == 'import':
    found, rest = options(args[1:], {'--change': 'change'})
    exported = json.loads(stdin)
    config = {'Env': None, 'Cmd': None, 'Entrypoint': None, 'User': '', 'WorkingDir': '', 'ExposedPorts': None,
              'Volumes': None, 'Labels': None}
    for change in found.get('change', []):
        instruction, _, value = change.partition(' ')
        if instruction == 'ENV':
            key, _, quoted = value.partition('=')
            text, left = unquote(quoted)
            assert not left, change
            config['Env'] = (config['Env'] or []) + [key + '=' + text]
        elif instruction == 'LABEL':
            key, left = unquote(value)
            assert left[:1] == '=', change
            text, left = unquote(left[1:])
            assert not left, change
            config['Labels'] = dict(config['Labels'] or {}, **{key: text})
        elif instruction == 'WORKDIR':
            config['WorkingDir'] = value
        elif instruction == 'USER':
            config['User'] = value
        elif instruction == 'EXPOSE':
            config['ExposedPorts'] = dict(config['ExposedPorts'] or {}, **{value: {}})
        elif instruction == 'VOLUME':
            config['Volumes'] = {path: {} for path in json.loads(value)}
        else:
            sys.exit('fake docker: import cannot take ' + change)
    item = add_image(exported['files'], config, exported['attrs'], [rest[-1]], 1)
    state['flattened'] = state.get('flattened', 0) + 1
    print(item['Id'])
else:
    sys.exit('fake docker: unexpected command ' + repr(args))
save()
if error:
    sys.exit(error)
if kind == 'late':
    sys.exit('planned failure after ' + args[0])
'''
# A clock that moves one second a call, so that runs in the same second get names of their own.
DATE = '''#!/bin/bash
n=$(( $(cat "$FAKE_STATE/clock" 2>/dev/null || echo 0) + ${CLOCK_STEP:-1} ))
echo "$n" > "$FAKE_STATE/clock"
case ${!#} in
    +%s) echo $((EPOCH_BASE + n)) ;;
    +%Y%m%dT%H%M%SZ) [[ -z ${FAKE_STAMP:-} ]] || { echo "$FAKE_STAMP"; exit; }
                     exec /bin/date -u -d "@$((EPOCH_BASE + n))" "${!#}" ;;
    *) exec /bin/date -u -d "@$((EPOCH_BASE + n))" "${!#}" ;;
esac
'''
# The login record of the terminal, as who -m prints it.
WHO = '''#!/bin/sh
[ -z "$FAKE_WHO" ] || echo "$FAKE_WHO"
'''
EPOCH_BASE = 1796601600        # 2026-12-07T00:00:00Z: the n-th reading of the clock names dev-20261207T00000nZ
CYCLE = '''#!/bin/bash
[[ ! -e /dev/fd/9 ]] || exit 1          # the lock would last as long as what this leaves running
printf '%s\\n' "$1" >> "$FAKE_STATE/cycle"
exit "${CYCLE_STATUS:-0}"
'''


def encode(text):
    return base64.b64encode(text.encode() if isinstance(text, str) else text).decode()


def said_listed(path):
    """What a rollback says at its end of the listing it saved at path, as it says it again when run again."""
    return re.compile(rf'换下的容器在家目录以外改过 \d+ 个文件或目录（不算 [^）]*），dev 里没有这些改动，清单：{re.escape(str(path))}\n')


def said_at_the_end(result, aside):
    """What a rollback that set aside the container named aside said at its end, after where that one is."""
    return result.stdout.split(f'换下的容器停着保留：{aside}。再换回去：', 1)[1].split('\n', 1)[1]


def setUpModule():
    """A shell cannot trap what it was started with ignored, as under nohup or in the background of a script."""
    for number in (signal.SIGHUP, signal.SIGINT, signal.SIGQUIT, signal.SIGTERM):
        if signal.getsignal(number) == signal.SIG_IGN:
            signal.signal(number, signal.SIG_DFL)


class Result:
    def __init__(self, returncode, stdout, stderr):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


def power_cut_on(host):
    """Every container stops; then Docker starts those with restart policy always."""
    for name, box in host.boxes().items():
        if box['State']['Running']:
            host.docker('stop', name)
    for name, box in host.boxes().items():
        if box['HostConfig']['RestartPolicy']['Name'] == 'always':
            host.docker('start', name)


class Rehearsal:
    """A host with one running container made as docwork.sh makes it, from an image tagged :checked."""

    def __init__(self, root):
        self.root = Path(root)
        self.source = self.root / 'source with spaces'
        (self.source / 'tests').mkdir(parents=True)
        for name in (*INSTALLED, 'rebuild.sh', 'Dockerfile', '.dockerignore'):
            if name != 'sing-box.json':
                shutil.copy2(SOURCE / name, self.source)
        shutil.copy2(SOURCE / 'sing-box.json', self.source)
        (self.source / 'tests/docker-cycle.sh').write_text(CYCLE)
        tools = self.root / 'tools'
        tools.mkdir()
        fake = FAKE_DOCKER.replace('INTERPRETER', sys.executable, 1)
        (tools / 'docker').write_text(fake.replace('INSTALLED_PATHS', repr(INSTALLED), 1)
                                      .replace('EPOCH_BASE', str(EPOCH_BASE), 1))
        (tools / 'docker').chmod(0o755)
        (tools / 'sleep').symlink_to('/bin/true')
        (tools / 'date').write_text(DATE.replace('EPOCH_BASE', str(EPOCH_BASE)))
        (tools / 'date').chmod(0o755)
        (tools / 'who').write_text(WHO)
        (tools / 'who').chmod(0o755)
        self.temp = self.root / 'temp'
        self.temp.mkdir()
        self.home = self.root / 'home'
        self.env = dict(os.environ, PATH=f'{tools}{os.pathsep}{os.defpath}', HOME=str(self.home),
                        TMPDIR=str(self.temp), FAKE_STATE=str(self.root))
        for name in ('TMUX', 'STY', 'SSH_CONNECTION', 'SUDO_USER'):
            self.env.pop(name, None)
        files = {path: encode('old ' + name + '\n') for name, path in INSTALLED.items() if name != 'sing-box.json'}
        files.update({
            INSTALLED['sing-box.json']: encode((SOURCE / 'sing-box.json').read_bytes()),
            '/usr/local/bin/sing-box': encode(b'\x7fELF the core of this container'),
            '/etc/ssh/ssh_host_ed25519_key.pub': encode('ssh-ed25519 AAAAhostkey root@box\n'),
            '/etc/ssh/ssh_host_rsa_key.pub': encode('ssh-rsa AAAArsakey root@box\n'),
            '/etc/ssh/sshd_config': encode('PasswordAuthentication yes\n'),
            '/etc/passwd': encode('root:x:0:0::/root:/bin/bash\ndev:x:1000:1000::/home/dev:/bin/bash\n'),
            '/etc/shadow': encode('root:*:1::::::\ndev:$6$secret:1::::::\n'),
            '/etc/sudoers': encode('root ALL=(ALL:ALL) ALL\n'),
            '/etc/sudoers.d/dev': encode('dev ALL=(ALL) ALL\n'),
            '/var/spool/cron/crontabs/dev': encode('0 3 * * * true\n'),
            '/var/lib/dpkg/status': encode('Package: openssh-server\nStatus: install ok installed\n'),
            '/tmp/session.sock': encode('stale'),
        })
        self.write({'serial': 0, 'containers': [], 'images': [{
            'Id': OLD_IMAGE, 'RepoTags': [f'{REPO}:checked', f'{REPO}:candidate'], 'files': files, 'layers': 7,
            'attrs': {'tmp': '1777', 'ping': '/usr/bin/ping cap_net_raw=ep'},
            'Config': {'Env': ['PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin', 'LANG=C.UTF-8'],
                       'Cmd': None, 'Entrypoint': ['/usr/local/sbin/docker-tun-entrypoint'], 'User': 'root',
                       'WorkingDir': '', 'Labels': None, 'ExposedPorts': None, 'Volumes': None,
                       'Healthcheck': {'Test': ['CMD', '/usr/local/bin/docker-tun-status', '--local']}}}]})
        self.docker('create', '--name', 'dev', *DOCWORK, f'{REPO}:checked')
        self.docker('start', 'dev')
        (self.root / 'calls').unlink()
        self.old_id = self.box('dev')['Id']

    def docker(self, *args, check=True):
        result = subprocess.run(['docker', *args], text=True, capture_output=True, env=dict(self.env, NO_WARMUP='1'))
        if check and result.returncode:
            raise AssertionError(result.stderr)
        return result.stdout

    def state(self):
        return json.loads((self.root / 'state.json').read_text())

    def write(self, state):
        (self.root / 'state.json').write_text(json.dumps(state, indent=1, sort_keys=True))

    def take(self, other):
        """The containers, images, clock and backups of rehearsal other, to go on from there apart from it."""
        self.write(other.state())
        clock = other.root / 'clock'
        if clock.exists():
            (self.root / 'clock').write_text(clock.read_text())
        backups = self.home / 'docker-tun-backup'
        shutil.rmtree(str(backups), ignore_errors=True)
        if (other.home / 'docker-tun-backup').exists():
            shutil.copytree(str(other.home / 'docker-tun-backup'), str(backups))

    def change(self, name, edit):
        """Edit the record of a container in place."""
        state = self.state()
        edit(next(box for box in state['containers'] if box['Name'] == '/' + name))
        self.write(state)

    def box(self, name):
        return next((box for box in self.state()['containers'] if box['Name'] == '/' + name), None)

    def edit(self, name, path, text):
        """A file that someone changes in container name, a second later on the rehearsal's clock."""
        clock = self.root / 'clock'
        moment = (int(clock.read_text()) if clock.exists() else 0) + 1
        clock.write_text(f'{moment}\n')

        def changed(box):
            box['files'][path] = encode(text)
            box['attrs'].setdefault('changed', {})[path] = EPOCH_BASE + moment
        self.change(name, changed)

    def boxes(self):
        return {box['Name'][1:]: box for box in self.state()['containers']}

    def tags(self):
        return {tag: item['Id'] for item in self.state()['images'] for tag in item['RepoTags']}

    def image(self, tag):
        return next(item for item in self.state()['images'] if tag in item['RepoTags'])

    def verbs(self):
        return [call[0] for call in self.calls()]

    def calls(self):
        path = self.root / 'calls'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def forget_calls(self):
        path = self.root / 'calls'
        if path.exists():
            path.unlink()

    def run(self, *args, stdin=subprocess.DEVNULL, session=False, tidy=True, **env):
        before = set(self.temp.iterdir())
        process = subprocess.Popen(['bash', str(self.source / 'rebuild.sh'), '--name', 'dev', *args], text=True,
                                   stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   env={**self.env, **env}, start_new_session=session)
        (self.root / 'pid').write_text(str(process.pid))
        try:
            stdout, stderr = process.communicate(timeout=120)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise
        finally:
            (self.root / 'pid').unlink()
        assert not tidy or set(self.temp.iterdir()) == before, 'left behind in TMPDIR'
        return Result(process.returncode, stdout, stderr)

    def shell(self, command):
        """A command that rebuild.sh printed, run as someone would paste it."""
        return subprocess.run(['bash', '-c', command], cwd='/', env=dict(self.env, NO_WARMUP='1'), text=True,
                              capture_output=True)

    def logs(self):
        return sorted((self.home / 'docker-tun-backup').glob('dev-rebuild-*.log'))

    def quiet(self):
        """Wait for what the fake daemon still carries out for clients that are gone."""
        with open(str(self.root / 'daemon.lock'), 'a') as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)


class RebuildTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.host = Rehearsal(temp.name)

    def assert_untouched(self, result, failed_kept=False):
        """The old container runs under its name with its policy, the tags are as they were."""
        boxes = self.host.boxes()
        dev = boxes.pop('dev')
        self.assertEqual(dev['Id'], self.host.old_id, result.stderr)
        self.assertTrue(dev['State']['Running'], result.stderr)
        self.assertEqual(dev['HostConfig']['RestartPolicy'], {'Name': 'always', 'MaximumRetryCount': 0})
        if failed_kept:
            (name, box), = boxes.items()
            self.assertRegex(name, r'^dev-failed-\d{8}T\d{6}Z$')
            self.assertFalse(box['State']['Running'])
            self.assertEqual(box['HostConfig']['RestartPolicy']['Name'], 'no')
        else:
            self.assertEqual(boxes, {}, result.stderr)
        tags = self.host.tags()
        self.assertEqual(tags[f'{REPO}:checked'], OLD_IMAGE)
        self.assertEqual([tag for tag in tags if 'rebuild-' in tag], [])

    def assert_rebuilt_but(self, result, tags=(), boxes=()):
        """assert_rebuilt, leaving out image tags and containers of someone else's that look like the script's own."""
        state = self.host.state()
        for item in state['images']:
            item['RepoTags'] = [tag for tag in item['RepoTags'] if tag not in tags]
        state['containers'] = [box for box in state['containers'] if box['Name'][1:] not in boxes]
        kept = self.host.state()
        self.host.write(state)
        try:
            return self.assert_rebuilt(result)
        finally:
            self.host.write(kept)

    def assert_rebuilt(self, result):
        """A new container runs under the name; the old one is kept, stopped, under a dated name."""
        self.assertEqual(result.returncode, 0, result.stderr)
        boxes = self.host.boxes()
        new, tags = boxes.pop('dev'), self.host.tags()
        (old_name, old), = boxes.items()
        self.assertRegex(old_name, r'^dev-\d{8}T\d{6}Z$')
        self.assertEqual(old['Id'], self.host.old_id)
        self.assertFalse(old['State']['Running'])
        self.assertEqual(old['HostConfig']['RestartPolicy']['Name'], 'no')
        self.assertTrue(new['State']['Running'])
        self.assertEqual(new['HostConfig']['RestartPolicy'], {'Name': 'always', 'MaximumRetryCount': 0})
        self.assertEqual(new['Image'], tags[f'{REPO}:checked'])
        self.assertEqual(tags[f'{REPO}:candidate'], tags[f'{REPO}:checked'])
        self.assertEqual([tag for tag in tags if 'rebuild-' in tag], [])
        return old_name, old, new

    def test_rebuilds_tests_and_replaces_keeping_settings_and_the_old_container(self):
        result = self.host.run()
        old_name, old, new = self.assert_rebuilt(result)
        # Everything of the old container but its image, name and restart policy; its hostname too.
        same = {key: value for key, value in old['HostConfig'].items() if key != 'RestartPolicy'}
        self.assertEqual({key: value for key, value in new['HostConfig'].items() if key != 'RestartPolicy'}, same)
        self.assertEqual(new['Mounts'], old['Mounts'])
        self.assertEqual(new['Config']['Env'], old['Config']['Env'])
        self.assertEqual(new['Config']['Hostname'], old['Config']['Hostname'])
        self.assertEqual(new['Config']['Hostname'], self.host.old_id[:12])
        # The scheme's files from this directory; the core, configuration, keys and accounts from the container.
        files = new['files']
        for name, path in INSTALLED.items():
            if name != 'sing-box.json':
                self.assertEqual(base64.b64decode(files[path]), (SOURCE / name).read_bytes(), name)
        for path in (INSTALLED['sing-box.json'], '/usr/local/bin/sing-box', '/etc/shadow', '/etc/ssh/ssh_host_rsa_key.pub',
                     '/tmp/session.sock'):
            self.assertEqual(files[path], old['files'][path], path)
        self.assertEqual((self.host.root / 'cycle').read_text(), new['Image'] + '\n')
        verbs = self.host.verbs()
        # The isolated test and the new container before the old one is stopped; the name only after the new one
        # passed; :checked only after that.
        self.assertLess(verbs.index('commit'), verbs.index('build'))
        self.assertLess(verbs.index('create'), verbs.index('stop'))
        self.assertLess(verbs.index('stop'), verbs.index('start'))
        self.assertLess(verbs.index('start'), verbs.index('rename'))
        self.assertLess(len(verbs) - 1 - verbs[::-1].index('update'), verbs.index('tag'))
        self.assertNotIn('import', verbs)
        create = next(call for call in self.host.calls() if call[0] == 'create')
        self.assertEqual(create[1:5], ['--name', 'dev-new', '--restart', 'no'])
        self.assertEqual(create[-1], f'{REPO}:candidate')
        self.assertIn('与容器里的部署文件相比：\n不同  entrypoint.sh', result.stdout)
        self.assertIn('相同  sing-box.json', result.stdout)
        self.assertIn('在家目录以外没有改过文件', result.stdout)
        self.assertNotIn('清单可能不全', result.stdout)
        # Its first checks fail while it comes up: it takes over after the retries.
        checks = [call for call in self.host.calls() if call == ['exec', new['Id'], 'docker-tun-status']]
        self.assertEqual(len(checks), 3)
        self.assertIn(f'--rollback {old_name}', result.stdout)
        self.assertIn(f'docker rm {old_name}', result.stdout)
        self.assertIn(f'新容器的主机名仍是 {self.host.old_id[:12]}（旧容器 ID 的前 12 位）', result.stdout)
        # The command that goes back comes last, after the one that removes what it would go back to.
        self.assertTrue(result.stdout.splitlines()[-1].startswith('换回旧容器：bash '), result.stdout)
        # Everything shown is also in the log, which the run names first.
        log, = self.host.logs()
        self.assertTrue(result.stderr.startswith(f'日志：{log}\n'), result.stderr)
        text = log.read_text()
        for line in (result.stdout + result.stderr).splitlines():
            self.assertIn(line, text)

    def test_check_builds_and_tests_and_leaves_the_container_and_the_tags_alone(self):
        tags = self.host.tags()
        result = self.host.run('--check')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('检查通过', result.stdout)
        self.assert_untouched(result)
        self.assertEqual(self.host.tags(), tags)
        verbs = self.host.verbs()
        self.assertIn('build', verbs)
        self.assertIn('create', verbs)            # the settings of a new container are compared under --check too
        self.assertFalse({'rename', 'stop', 'start', 'update', 'tag'} & set(verbs))
        build = next(call for call in self.host.calls() if call[0] == 'build')
        create = next(call for call in self.host.calls() if call[0] == 'create')
        self.assertRegex(build[build.index('-t') + 1], rf'^{REPO}:rebuild-check-\d{{8}}T\d{{6}}Z$')
        self.assertEqual(create[-1], build[build.index('-t') + 1])
        self.assertEqual(len(self.host.state()['images']), 1)
        self.assertTrue((self.host.root / 'cycle').read_text().startswith('sha256:'))

    def test_flatten_carries_the_image_settings_and_drops_tmp(self):
        self.host.change('dev', lambda box: box['Config'].update(
            WorkingDir='/home/dev', Env=box['Config']['Env'] + ['QUOTED=a "b" \\c $HOME'],
            Labels={'maintainer': 'some "one" $x'}))
        result = self.host.run('--flatten')
        _, old, new = self.assert_rebuilt(result)
        self.assertEqual(self.host.state()['flattened'], 1)
        self.assertNotIn('/tmp/session.sock', new['files'])
        for key in ('Env', 'WorkingDir', 'Labels'):
            self.assertEqual(new['Config'][key], old['Config'][key], key)
        self.assertFalse([name for name in self.host.boxes() if '-flat-' in name])
        build = next(call for call in self.host.calls() if call[0] == 'build')
        self.assertIn(f'BASE_IMAGE={REPO}:rebuild-flat-', ' '.join(build))

    def test_flatten_refuses_what_an_import_cannot_carry(self):
        self.host.change('dev', lambda box: box['Config'].update(StopSignal='SIGINT'))
        result = self.host.run('--flatten')
        self.assertEqual(result.returncode, 1)
        self.assertIn('StopSignal', result.stderr)
        self.assert_untouched(result)
        self.assertNotIn('commit', self.host.verbs())

    def test_a_failed_isolated_test_changes_nothing(self):
        result = self.host.run(CYCLE_STATUS='1')
        self.assertEqual(result.returncode, 1)
        self.assertIn('隔离测试没有通过', result.stderr)
        self.assert_untouched(result)
        self.assertFalse({'rename', 'stop', 'update', 'tag'} & set(self.host.verbs()))

    def test_a_new_container_that_fails_its_acceptance_is_kept_and_the_old_one_comes_back(self):
        result = self.host.run(NEW_STATUS='1')
        self.assertEqual(result.returncode, 1)
        self.assertIn('新容器（', result.stderr)
        self.assertIn('没有通过 docker-tun-status', result.stderr)
        self.assertIn('原来的 dev 已经回来，在运行，docker-tun-status 通过，重启策略 always', result.stderr)
        self.assertIn('新容器停着留作诊断：dev-failed-', result.stderr)
        self.assert_untouched(result, failed_kept=True)
        self.assertEqual(self.host.box('dev')['attrs']['starts'], 2)
        self.assertEqual(sorted(path.suffix for path in (self.host.home / 'docker-tun-backup').iterdir()), ['.log'])
        # The old container kept its name and policy until the put-back, which starts with the diagnostics.
        calls = self.host.calls()
        before = calls[:calls.index(next(call for call in calls if call[0] == 'logs'))]
        touched = [call for call in before if call[0] in ('rename', 'update') and self.host.old_id in call]
        self.assertEqual(touched, [])

    def test_a_swap_that_does_not_happen_keeps_no_listing(self):
        result = self.host.run(NEW_STATUS='1', CHANGE_AFTER_COMMIT='/root/.bashrc')
        self.assertEqual(result.returncode, 1)
        self.assert_untouched(result, failed_kept=True)
        self.assertEqual(sorted(path.suffix for path in (self.host.home / 'docker-tun-backup').iterdir()), ['.log'])
        # Kept before the swap, and dropped when the rollback does not happen either.
        self.setUp()
        old_name, _, _ = self.assert_rebuilt(self.host.run())
        self.host.edit('dev', '/etc/demo.conf', 'demo\n')
        self.host.change(old_name, lambda box: box['attrs'].update(status=1))
        result = self.host.run('--rollback', old_name)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(sorted(path.name for path in (self.host.home / 'docker-tun-backup').iterdir()
                                if path.suffix != '.log'), [f'{old_name}.retired'])

    def test_acceptance_begins_no_try_after_about_ninety_seconds(self):
        # A try whose probes all time out takes some 20 seconds. The fake clock moves 20 seconds a reading: one
        # before the first try, one after each that fails; the fifth ends at 100. A sixth run is for the log.
        result = self.host.run(NEW_STATUS='1', CLOCK_STEP='20')
        self.assertEqual(result.returncode, 1)
        self.assertIn('没有通过 docker-tun-status', result.stderr)
        failed, = [box for name, box in self.host.boxes().items() if name.startswith('dev-failed-')]
        tries = [call for call in self.host.calls() if call[0] == 'exec' and call[1:] == [failed['Id'], 'docker-tun-status']]
        self.assertEqual(len(tries), 6)
        self.assert_untouched(result, failed_kept=True)

    def test_settings_a_new_container_would_not_get_stop_it_before_the_old_one_is_touched(self):
        for args in ([], ['--check']):
            with self.subTest(args):
                self.setUp()
                self.host.change('dev', lambda box: box['HostConfig'].update(Memory=1 << 30))
                result = self.host.run(*args)
                self.assertEqual(result.returncode, 1)
                self.assertIn('HostConfig.Memory', result.stderr)
                self.assert_untouched(result)
                self.assertFalse({'rename', 'stop', 'update'} & set(self.host.verbs()))
                self.assertEqual(self.host.box('dev')['attrs']['starts'], 1)

    def test_command_hostname_and_stop_timeout_of_the_old_container_are_kept(self):
        self.host.change('dev', lambda box: box['Config'].update(Hostname='devbox', StopTimeout=30, Cmd=['--verbose']))
        result = self.host.run()
        _, old, new = self.assert_rebuilt(result)
        for key in ('Hostname', 'StopTimeout', 'Cmd'):
            self.assertEqual(new['Config'][key], old['Config'][key], key)
        create = next(call for call in self.host.calls() if call[0] == 'create')
        self.assertEqual(create[-2:], [f'{REPO}:candidate', '--verbose'])
        self.assertNotIn('主机名仍是', result.stdout)

    def test_files_already_in_the_container_are_said_to_be_only_baked_in(self):
        def current(box):
            for name, path in INSTALLED.items():
                if name != 'sing-box.json':
                    box['files'][path] = encode((SOURCE / name).read_bytes())
        self.host.change('dev', current)
        result = self.host.run('--check')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('部署文件与容器里的相同：新镜像固化的就是容器现在运行的文件', result.stdout)
        self.assertNotIn('不同  ', result.stdout)

    def test_mounts_a_new_container_could_not_take_over_are_refused_before_anything(self):
        def anonymous(box):
            box['Mounts'].append({'Type': 'volume', 'Name': 'f' * 64, 'Source': '/var/lib/docker/volumes/x/_data',
                                  'Destination': '/var/lib/data', 'RW': True, 'Propagation': ''})
        self.host.change('dev', anonymous)
        result = self.host.run()
        self.assertEqual(result.returncode, 1)
        self.assertIn('volume /var/lib/data', result.stderr)
        self.assert_untouched(result)
        self.assertNotIn('commit', self.host.verbs())

    def test_refusals_before_the_snapshot(self):
        cases = {
            'not running': (lambda box: box['State'].update(Running=False), '没有运行'),
            'failing status': (lambda box: box['attrs'].update(status=1), '现有容器没有通过 docker-tun-status'),
            'a configuration config.py refuses': (
                lambda box: box['files'].update({INSTALLED['sing-box.json']: encode('{"route": {}, "route": {}}')}),
                'config.py 不接受'),
            'too little space': (lambda box: box['attrs'].update(size_rw=1 << 60), '只剩'),
            'a size Docker could not read': (lambda box: box['attrs'].update(size_rw=-1), '读不出容器 dev 的大小'),
            'a missing core': (lambda box: box['files'].pop('/usr/local/bin/sing-box'), '读不到容器里的 sing-box'),
        }
        for case, (edit, message) in cases.items():
            with self.subTest(case):
                self.setUp()
                self.host.change('dev', edit)
                result = self.host.run()
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(message, result.stderr)
                self.assertNotIn('commit', self.host.verbs())

    def test_what_colleagues_change_after_the_snapshot_stops_the_swap(self):
        for path in ('/etc/shadow', '/etc/sudoers.d/colleague', '/etc/ssh/sshd_config', '/var/spool/cron/crontabs/dev',
                     '/var/lib/dpkg/status', INSTALLED['sing-box.json'], '/usr/local/bin/sing-box',
                     '/etc/ssh/ssh_host_ed25519_key.pub'):
            with self.subTest(path):
                self.setUp()
                result = self.host.run(CHANGE_AFTER_COMMIT=path)
                self.assertEqual(result.returncode, 1)
                self.assertIn('之后容器里的账号、sudo、sshd 配置、计划任务、软件包、代理配置或核心有改动', result.stderr)
                self.assert_untouched(result)
                self.assertFalse({'rename', 'stop', 'update'} & set(self.host.verbs()))

    def test_core_given_replaces_the_container_s_own_and_nothing_else(self):
        core = self.host.root / 'new core'
        core.write_bytes(b'\x7fELF a newer core')
        result = self.host.run('--core', str(core))
        _, old, new = self.assert_rebuilt(result)
        self.assertEqual(base64.b64decode(new['files']['/usr/local/bin/sing-box']), core.read_bytes())
        self.assertNotEqual(new['files']['/usr/local/bin/sing-box'], old['files']['/usr/local/bin/sing-box'])
        self.assertEqual(new['files'][INSTALLED['sing-box.json']], old['files'][INSTALLED['sing-box.json']])
        self.assertIn(f'核心换成 {core}', result.stdout)
        # The configuration is still compared; the core of the container no longer.
        for path, swapped in ((INSTALLED['sing-box.json'], False), ('/usr/local/bin/sing-box', True)):
            with self.subTest(path):
                self.setUp()
                core = self.host.root / 'new core'
                core.write_bytes(b'\x7fELF a newer core')
                result = self.host.run('--core', str(core), CHANGE_AFTER_COMMIT=path)
                if swapped:
                    self.assert_rebuilt(result)
                else:
                    self.assertEqual(result.returncode, 1)
                    self.assert_untouched(result)
        self.host.forget_calls()
        result = self.host.run('--core', str(self.host.root / 'none'))
        self.assertEqual(result.returncode, 1)
        self.assertIn('没有核心文件', result.stderr)
        self.assertEqual(self.host.verbs(), [])

    def test_other_files_changed_after_the_snapshot_are_listed(self):
        result = self.host.run(CHANGE_AFTER_COMMIT='/root/.bashrc')
        old_name, old, new = self.assert_rebuilt(result)
        self.assertIn('/root/.bashrc', old['files'])
        self.assertNotIn('/root/.bashrc', new['files'])
        listing = self.host.home / 'docker-tun-backup' / f'{old_name}.changed'
        self.assertEqual(listing.read_text(), '/root/.bashrc\n')
        self.assertIn('在家目录以外改过 1 个文件或目录', result.stdout)
        self.assertIn(str(listing), result.stdout)
        self.assertIn(f'找到 1 个文件或目录，清单先存为 {listing}（替换没有完成会删掉）。', result.stdout)

    def test_a_listing_that_fails_or_meets_errors_says_so(self):
        with tempfile.TemporaryDirectory() as directory:
            counting = Rehearsal(directory)
            self.assertEqual(counting.run().returncode, 0)
            index = next(number for number, call in enumerate(counting.calls())
                         if call[0] == 'exec' and call[2:4] == ['/bin/sh', '-c'] and call[4].startswith('{ find'))
        def window(old_name):
            return (self.host.home / 'docker-tun-backup' / f'{old_name}.retired').read_text().splitlines()[3]

        for kind in ('fail', 'late'):
            with self.subTest(kind):
                self.setUp()
                result = self.host.run(FAULT=f'{index} {kind}', CHANGE_AFTER_COMMIT='/root/.bashrc')
                old_name, _, _ = self.assert_rebuilt(result)
                self.assertRegex(window(old_name), r'^\d+ unlisted$')
                self.assertIn('没能列出快照（', result.stdout)
                self.assertIn('之后旧容器在家目录以外改过的文件；改过的话，新容器里没有这些改动', result.stdout)
                self.assertNotIn('没有改过文件', result.stdout)
        # Output cut short, with no error from docker exec: not taken for the whole listing.
        self.setUp()
        result = self.host.run(FIND_TRUNCATED='1', CHANGE_AFTER_COMMIT='/root/.bashrc')
        old_name, _, _ = self.assert_rebuilt(result)
        self.assertRegex(window(old_name), r'^\d+ unlisted$')
        self.assertIn('没能列出快照（', result.stdout)
        self.assertNotIn('改过 1 个文件或目录', result.stdout)
        self.setUp()
        result = self.host.run(FIND_ERRORS='1', CHANGE_AFTER_COMMIT='/root/.bashrc')
        old_name, _, _ = self.assert_rebuilt(result)
        self.assertIn('在家目录以外改过 1 个文件或目录', result.stdout)
        self.assertIn('列这些文件时 find 报了错，清单可能不全', result.stdout)
        self.assertEqual((self.host.home / 'docker-tun-backup' / f'{old_name}.changed').read_text(), '/root/.bashrc\n')
        self.assertRegex(window(old_name), r'^\d+ unlisted$')
        # Back to the old container and to the new one again: the end names that listing, and that it may not be whole.
        self.assertEqual(self.host.run('--rollback', old_name).returncode, 0)
        aside, = [name for name in self.host.boxes() if name != 'dev']
        result = self.host.run('--rollback', aside)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('换下的容器以前也换下过，那时列出的改动 dev 里多半也没有：'
                      f'{self.host.home / "docker-tun-backup" / old_name}.changed（那次的清单可能不全）\n', result.stdout)
        # Errors and nothing found: not said to be nothing.
        self.setUp()
        result = self.host.run(FIND_ERRORS='1')
        old_name, _, _ = self.assert_rebuilt(result)
        self.assertIn('没有找到快照（', result.stdout)
        self.assertIn('之后旧容器在家目录以外改过的文件（不算 /tmp、/var/tmp、/run、/var/log、/var/cache），但 find 中途报了错，可能有漏掉的',
                      result.stdout)
        self.assertNotIn('没有改过文件', result.stdout)
        self.assertNotIn('清单可能不全', result.stdout)
        self.assertFalse((self.host.home / 'docker-tun-backup' / f'{old_name}.changed').exists())
        self.assertRegex(window(old_name), r'^\d+ unlisted$')

    def test_the_listing_ends_when_it_is_taken_and_what_changes_after_is_still_checked(self):
        # A change at the time of the listing: the listing says when it ended, and the last reading of the facts,
        # after it, stops the swap.
        result = self.host.run(CHANGE_DURING_LISTING='/etc/shadow')
        self.assertEqual(result.returncode, 1)
        self.assertIn('之后容器里的账号、sudo、sshd 配置、计划任务、软件包、代理配置或核心有改动', result.stderr)
        self.assert_untouched(result)
        # Elsewhere it is only past the end of the listing.
        self.setUp()
        result = self.host.run(CHANGE_DURING_LISTING='/root/.bashrc')
        self.assert_rebuilt(result)
        self.assertIn('之后旧容器在家目录以外没有改过文件', result.stdout)
        self.assertRegex(result.stdout, r'清单截至 \d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC；此后到容器停下之间（通常几秒）的改动没有列出')

    def test_a_listing_that_cannot_be_kept_spoils_nothing(self):
        backups = self.host.home / 'docker-tun-backup'
        backups.mkdir(parents=True)
        blocker = backups / 'dev-20261207T000001Z.changed'
        blocker.symlink_to(self.host.root / 'gone' / 'x')      # where the listing would go: cp will not write through
        result = self.host.run(CHANGE_AFTER_COMMIT='/root/.bashrc')
        old_name, _, _ = self.assert_rebuilt(result)
        self.assertEqual(old_name, 'dev-20261207T000001Z')
        self.assertNotIn('注意：清单没能存进', result.stderr)
        self.assertIn(f'注意：清单没能存进 {blocker}，下面直接列出（最多 200 项）\n'
                      '快照（', result.stdout)
        self.assertIn('之后旧容器在家目录以外改过 1 个文件或目录（不算 /tmp、/var/tmp、/run、/var/log、/var/cache），新容器里没有这些改动：\n/root/.bashrc\n',
                      result.stdout)
        self.assertNotIn('清单：', result.stdout)
        self.assertIn(f'--rollback {old_name}', result.stdout)
        self.assertRegex((backups / f'{old_name}.retired').read_text().splitlines()[3], r'^\d+ unlisted$')
        # A rollback whose listing cannot be kept says so at its end, with the listing, as part of what it says; its
        # record has it as not kept.
        blocker.unlink()
        self.host.edit('dev', '/etc/added-in-new.conf', 'new\n')
        with tempfile.TemporaryDirectory() as directory:
            counting = Rehearsal(directory)
            counting.take(self.host)
            self.assertEqual(counting.run('--rollback', old_name).returncode, 0)
            aside, = [name for name in counting.boxes() if name != 'dev']
        blocker = backups / f'{aside}.changed'
        blocker.symlink_to(self.host.root / 'gone' / 'y')
        result = self.host.run('--rollback', old_name)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([name for name in self.host.boxes() if name != 'dev'], [aside])
        said = said_at_the_end(result, aside)
        self.assertTrue(said.startswith(f'注意：清单没能存进 {blocker}，下面直接列出（最多 200 项）\n自 '), said)
        self.assertIn('，dev 里没有这些改动：\n/etc/added-in-new.conf\n', said)
        self.assertNotIn('注意：清单没能存进', result.stderr)
        self.assertEqual(result.stdout.count('注意：清单没能存进'), 1)
        self.assertRegex((backups / f'{aside}.retired').read_text().splitlines()[3], r'^\d+ unlisted$')
        # To the new container again: what the old one changed after the snapshot was not kept as a list; the end says
        # so, and where that run's output is, which has it.
        result = self.host.run('--rollback', aside)
        self.assertEqual(result.returncode, 0, result.stderr)
        log = backups / f'dev-rebuild-{old_name[len("dev-"):]}.log'
        self.assertIn('之后旧容器在家目录以外改过 1 个文件或目录', log.read_text())
        self.assertIn('/root/.bashrc\n', log.read_text())
        self.assertRegex(result.stdout, r'换下的容器以前（[^）]+）也换下过，那次没有列全或没能存下它改过的文件（那次运行的输出在 '
                                        + re.escape(str(log)) + r'），那之前它的一些改动 dev 里多半也没有。\n')

    def test_acls_stop_the_rebuild_and_other_attributes_are_named(self):
        acl = 'acl "/srv/shared" system.posix_acl_access,system.posix_acl_default\n'
        tagged = 'xattr "/opt/tool/download.tgz" user.xdg.origin.url\n'
        # What systemd-tmpfiles gives the journal (tmpfiles.d/systemd.conf): named, not refused.
        tools = ''.join(f'acl "{path}" system.posix_acl_access\n'
                        for path in ('/var/log/journal', '/var/log/journal/0123', '/var/log/journal/0123/system.journal',
                                     '/run/log/journal'))
        self.host.change('dev', lambda box: box['attrs'].update(xattrs=tagged + tools + acl))
        result = self.host.run()
        self.assertEqual(result.returncode, 1)
        self.assertIn('家目录以外有 1 个文件或目录带 ACL', result.stderr)
        self.assertIn('"/srv/shared" system.posix_acl_access,system.posix_acl_default', result.stderr)
        self.assertIn('sudo apt-get install acl', result.stderr)
        self.assertIn('sudo setfacl --restore=$HOME/acl-backup.txt', result.stderr)
        self.assertNotIn('journal', result.stderr)
        self.assertNotIn('commit', self.host.verbs())
        # Anywhere else, near the journal or under what changes anyway, an ACL may be a colleague's way in.
        for near in ('/var/log', '/var/log/app', '/var/log/journalx', '/run/log/journal2', '/tmp/x y', '/var/tmp/t',
                     '/var/cache/c', '/srv/my dir'):
            with self.subTest(near):
                self.setUp()
                self.host.change('dev', lambda box: box['attrs'].update(xattrs=f'acl "{near}" system.posix_acl_access\n'))
                result = self.host.run()
                self.assertEqual(result.returncode, 1)
                self.assertIn(f'"{near}" system.posix_acl_access', result.stderr)
        self.setUp()
        self.host.change('dev', lambda box: box['attrs'].update(xattrs=tagged + tools))
        result = self.host.run()
        self.assert_rebuilt(result)
        self.assertIn('家目录以外有 5 个文件或目录带扩展属性，新镜像里不会有', result.stdout)
        self.assertIn('"/opt/tool/download.tgz" user.xdg.origin.url', result.stdout)
        self.assertIn('"/var/log/journal" system.posix_acl_access', result.stdout)
        self.assertIn('其中 journal 目录的 ACL 是 systemd 升级时 systemd-tmpfiles 加的', result.stdout)
        self.assertNotIn('只列前 20 个', result.stdout)
        self.setUp()
        self.host.change('dev', lambda box: box['attrs'].update(xattrs=tagged + 'xattr "/var/log/journal" user.a\n'))
        result = self.host.run()
        self.assert_rebuilt(result)
        self.assertNotIn('systemd-tmpfiles', result.stdout)
        # Thousands of them: the first twenty named, and the reason given all the same.
        self.setUp()
        many = ''.join(f'acl "/srv/shared/{number}" system.posix_acl_access\n' for number in range(5000))
        self.host.change('dev', lambda box: box['attrs'].update(xattrs=many))
        result = self.host.run()
        self.assertEqual(result.returncode, 1)
        self.assertIn('家目录以外有 5000 个文件或目录带 ACL', result.stderr)
        self.assertIn('"/srv/shared/19" system.posix_acl_access', result.stderr)
        self.assertNotIn('"/srv/shared/20" system.posix_acl_access', result.stderr)
        self.assertIn('setfacl --restore', result.stderr)
        self.setUp()
        many = ''.join(f'xattr "/opt/{number}" user.a\n' for number in range(5000))
        self.host.change('dev', lambda box: box['attrs'].update(xattrs=many))
        result = self.host.run()
        self.assert_rebuilt(result)
        self.assertIn('家目录以外有 5000 个文件或目录带扩展属性，新镜像里不会有（docker commit 只带 security.capability），只列前 20 个', result.stdout)
        self.assertIn('"/opt/19" user.a', result.stdout)
        self.assertNotIn('"/opt/20" user.a', result.stdout)

    def test_an_image_near_docker_s_limit_on_layers_needs_flatten(self):
        # Docker registers no layer on a parent 125 deep (the fake does as moby does): a rebuild leaves 124 at most.
        def layered(count):
            state = self.host.state()
            state['images'][0]['layers'] = count
            self.host.write(state)
        layered(118)
        result = self.host.run()
        self.assertEqual(result.returncode, 1)
        self.assertIn('已有 118 层', result.stderr)
        self.assertIn('请加 --flatten', result.stderr)
        self.assertNotIn('commit', self.host.verbs())
        self.assert_rebuilt(self.host.run('--flatten'))
        self.assertEqual(self.host.image(f'{REPO}:checked')['layers'], 7)
        # 117 becomes 124: the next rebuild needs --flatten, and works with it.
        self.setUp()
        layered(117)
        result = self.host.run()
        self.assert_rebuilt(result)
        self.assertEqual(self.host.image(f'{REPO}:checked')['layers'], 124)
        self.assertIn('提示：新镜像有 124 层，下次重建请加 --flatten', result.stdout)
        self.assertEqual(self.host.run().returncode, 1)
        result = self.host.run('--flatten')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.host.image(f'{REPO}:checked')['layers'], 7)
        self.setUp()
        layered(111)
        self.assertIn('提示：新镜像有 118 层，下次重建请加 --flatten', self.host.run().stdout)
        self.setUp()
        layered(110)
        self.assertNotIn('下次重建请加 --flatten', self.host.run().stdout)
        self.setUp()
        self.assertNotIn('下次重建请加 --flatten', self.host.run().stdout)
        # At 125 not even a snapshot can be taken.
        for options in ([], ['--flatten']):
            with self.subTest(options=options):
                self.setUp()
                layered(125)
                result = self.host.run(*options)
                self.assertEqual(result.returncode, 1)
                self.assertIn('已有 125 层，到了 Docker 的上限 125，连快照都拍不了', result.stderr)
                self.assertNotIn('commit', self.host.verbs())

    def test_what_a_run_killed_outright_left_is_removed_and_named(self):
        for box in ('dev-flat-20261206T000009Z', 'dev-flat-mine'):
            self.host.docker('create', '--name', box, f'{REPO}:checked')
        for tag in ('rebuild-base-20261206T000009Z', 'rebuild-check-20261206T000009Z', 'rebuild-mine', 'kept',
                    'rebuild-base-keep', 'rebuild-flat-20261206T000009Z-mine'):
            self.host.docker('tag', f'{REPO}:checked', f'{REPO}:{tag}')
        result = self.host.run()
        self.assert_rebuilt_but(result, tags=[f'{REPO}:rebuild-mine', f'{REPO}:rebuild-base-keep',
                                              f'{REPO}:rebuild-flat-20261206T000009Z-mine'], boxes=['dev-flat-mine'])
        self.assertIn('dev-flat-mine', self.host.boxes())
        self.assertIn('删除了以前的重建被打断时留下的容器 dev-flat-20261206T000009Z', result.stderr)
        self.assertIn(f'删除了以前的重建被打断时留下的镜像标签 {REPO}:rebuild-base-20261206T000009Z', result.stderr)
        self.assertIn(f'删除了以前的重建被打断时留下的镜像标签 {REPO}:rebuild-check-20261206T000009Z', result.stderr)
        tags = self.host.tags()
        for tag in ('rebuild-mine', 'kept', 'rebuild-base-keep', 'rebuild-flat-20261206T000009Z-mine'):
            self.assertIn(f'{REPO}:{tag}', tags)

    def test_kept_containers_that_docker_would_start_too_are_named(self):
        # always: started again with Docker even if stopped by hand. unless-stopped and on-failure: it depends on
        # how the container stopped.
        for box, policy in (('dev-20261201T000000Z', 'always'), ('dev-20261202T000000Z', 'unless-stopped'),
                            ('dev-failed-20261203T000000Z', 'on-failure'), ('dev-failed-20261201T000000Z', 'no'),
                            ('dev-copy', 'always')):
            self.host.docker('create', '--name', box, '--restart', policy, f'{REPO}:checked')
            self.host.docker('start', box)
            self.host.docker('stop', box)
        result = self.host.run()
        self.assert_rebuilt_but(result, boxes=['dev-20261201T000000Z', 'dev-20261202T000000Z', 'dev-failed-20261203T000000Z',
                                               'dev-failed-20261201T000000Z', 'dev-copy'])
        self.assertIn('注意：以前重建留下的 dev-20261201T000000Z 重启策略是 always，Docker 服务或宿主重启时它会和 dev 一起启动',
                      result.stderr)
        self.assertIn('注意：以前重建留下的 dev-20261202T000000Z 重启策略是 unless-stopped，Docker 服务或宿主重启时它可能和 dev 一起启动',
                      result.stderr)
        self.assertIn('注意：以前重建留下的 dev-failed-20261203T000000Z 重启策略是 on-failure，Docker 服务或宿主重启时它可能和 dev 一起启动',
                      result.stderr)
        for box in ('dev-20261201T000000Z', 'dev-20261202T000000Z', 'dev-failed-20261203T000000Z'):
            self.assertIn(f'docker update --restart=no {box}', result.stderr)
        self.assertNotIn('dev-failed-20261201T000000Z', result.stderr)
        self.assertNotIn('dev-copy', result.stderr)

    def test_restart_policy_is_carried_over_and_named(self):
        for policy in ('unless-stopped', 'on-failure:3', 'no'):
            with self.subTest(policy):
                self.setUp()
                self.host.docker('update', f'--restart={policy}', 'dev')
                result = self.host.run()
                self.assertEqual(result.returncode, 0, result.stderr)
                name, _, retries = policy.partition(':')
                self.assertEqual(self.host.box('dev')['HostConfig']['RestartPolicy'],
                                 {'Name': name, 'MaximumRetryCount': int(retries or 0)})
                self.assertIn(f'重启策略是 {policy}', result.stderr)
                self.assertIn('不会自己启动' if policy == 'no' else '不一定会自己启动', result.stderr)

    def test_lock_is_shared_with_upgrade(self):
        holder = subprocess.Popen(['flock', str(self.host.source), 'sleep', '30'])
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        deadline = time.monotonic() + 10
        while subprocess.run(['flock', '-n', str(self.host.source), 'true']).returncode == 0:
            self.assertLess(time.monotonic(), deadline)
        result = self.host.run()
        self.assertEqual(result.returncode, 1)
        self.assertIn('另一个 upgrade.sh 或 rebuild.sh 还在进行', result.stderr)
        self.assertEqual(self.host.verbs(), [])

    def test_a_terminal_that_reaches_the_host_through_the_container_is_refused(self):
        master, terminal = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, terminal)

        def through(host):
            address = host.box('dev')['NetworkSettings']['Networks']['bridge']['IPAddress']
            self.assertTrue(address)
            return f'{address} 50022 172.17.0.1 22'

        result = self.host.run(stdin=terminal, SSH_CONNECTION=through(self.host))
        self.assertEqual(result.returncode, 1)
        self.assertIn('这个终端经容器连到宿主机', result.stderr)
        self.assertIn('tmux new -s rebuild', result.stderr)
        self.assert_untouched(result)
        self.assertNotIn('commit', self.host.verbs())
        # --check swaps nothing; another way in only gets advice; tmux outlives the connection.
        result = self.host.run('--check', stdin=terminal, SSH_CONNECTION=through(self.host))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('提示：', result.stderr)
        result = self.host.run(stdin=terminal, SSH_CONNECTION='192.0.2.7 50022 10.0.0.1 22')
        self.assertIn('提示：不在 tmux 或 screen 里', result.stderr)
        self.assert_rebuilt(result)
        self.setUp()
        result = self.host.run(stdin=terminal, SSH_CONNECTION=through(self.host), TMUX='/tmp/tmux-1000/default,7,0')
        self.assertNotIn('提示：', result.stderr)
        self.assert_rebuilt(result)
        # sudo drops SSH_CONNECTION, TMUX and STY: the login record of the terminal still tells.
        self.setUp()
        address = through(self.host).split()[0]
        result = self.host.run(stdin=terminal, SUDO_USER='dev', FAKE_WHO=f'dev      pts/3        2026-12-07 15:00 ({address})')
        self.assertEqual(result.returncode, 1)
        self.assertIn('这个终端经容器连到宿主机', result.stderr)
        self.assert_untouched(result)
        result = self.host.run(stdin=terminal, SUDO_USER='dev', FAKE_WHO='dev      pts/3        2026-12-07 15:00 (tmux(77).%0)')
        self.assertIn('提示：经 sudo 运行，看不出是否在 tmux 或 screen 里', result.stderr)
        self.assert_rebuilt(result)

    def test_a_new_container_left_by_a_run_cut_off_is_cleared_or_explained(self):
        # Made by a rebuild, stopped, never started: it goes.
        self.host.docker('create', '--name', 'dev-new', f'{REPO}:candidate')
        result = self.host.run()
        self.assert_rebuilt(result)
        self.assertIn('删除了上次重建留下的 dev-new（停着，从没启动过）', result.stderr)
        # Someone else's container of that name, or one that ran and may have served: not without asking.
        for made, message in (([f'{REPO}:checked'], '不是重建留下的'), ([f'{REPO}:candidate'], '运行过')):
            with self.subTest(message):
                self.setUp()
                self.host.docker('create', '--name', 'dev-new', '-p', '2222:22', *made)
                if message == '运行过':
                    self.host.docker('start', 'dev-new')
                    self.host.docker('stop', 'dev-new')
                result = self.host.run()
                self.assertEqual(result.returncode, 1)
                self.assertIn(message, result.stderr)
                self.assertNotIn('docker start dev', result.stderr)
                self.assertNotIn('--restart=always', result.stderr)
                self.assertIn('dev-new', self.host.boxes())
                self.assertNotIn('commit', self.host.verbs())
        # One that ran while the container under the name was stopped and lost its policy, or was renamed.
        self.setUp()
        self.host.docker('create', '--name', 'dev-new', f'{REPO}:candidate')
        self.host.docker('start', 'dev-new')
        self.host.docker('stop', 'dev-new')
        self.host.docker('update', '--restart=no', 'dev')
        self.host.docker('stop', 'dev')
        result = self.host.run()
        self.assertEqual(result.returncode, 1)
        self.assertIn('运行过', result.stderr)
        self.assertIn('dev 现在停着，用它就执行 docker start dev', result.stderr)
        self.assertIn('dev 的重启策略现在是 no，原来是 always 的话执行 docker update --restart=always dev', result.stderr)
        self.host.docker('rename', 'dev', 'dev-20261206T000009Z')
        result = self.host.run()
        self.assertEqual(result.returncode, 1)
        self.assertIn('运行过', result.stderr)
        self.assertIn('dev 不存在，用原来的容器就把它', result.stderr)
        # Running, it holds the ports of the old container, which waits under the name or under a dated one.
        self.setUp()
        self.host.docker('stop', 'dev')
        self.host.docker('create', '--name', 'dev-new', *DOCWORK[:-2], f'{REPO}:checked')
        self.host.docker('start', 'dev-new')
        result = self.host.run()
        self.assertEqual(result.returncode, 1)
        fix = re.search(r'不要它就执行：(.*)', result.stderr)[1]
        self.assertEqual(fix, 'docker rm -f dev-new && docker start dev')
        self.assertIn('可能已经替 dev 服务过', result.stderr)
        keep = re.search(r'保留它：(.*)；不要它', result.stderr)[1]
        image = self.host.box('dev-new')['Image']
        aside = re.search(r'docker rename dev (dev-\d{8}T\d{6}Z) ', keep)[1]
        self.assertEqual(keep, f'docker update --restart=no dev && docker rename dev {aside} && docker rename dev-new dev && '
                               f'docker update --restart=always dev && docker tag {image[len("sha256:"):]} {REPO}:checked')
        with tempfile.TemporaryDirectory() as directory:     # kept, in a copy of the rehearsal
            copy = Rehearsal(directory)
            copy.take(self.host)
            kept = copy.shell(keep)
            self.assertEqual(kept.returncode, 0, kept.stderr)
            policies = {name: (box['HostConfig']['RestartPolicy']['Name'], box['State']['Running'])
                        for name, box in copy.boxes().items()}
            self.assertEqual(policies, {'dev': ('always', True), aside: ('no', False)})
            self.assertEqual(copy.box('dev')['Image'], image)
            self.assertEqual(copy.tags()[f'{REPO}:checked'], image)
        # Cut off before the old container gave up a policy of its own: keeping the new one keeps that policy.
        self.host.docker('update', '--restart=unless-stopped', 'dev')
        result = self.host.run()
        keep = re.search(r'保留它：(.*)；不要它', result.stderr)[1]
        self.assertIn('docker rename dev-new dev && docker update --restart=unless-stopped dev && ', keep)
        self.assertIn('不要它就执行：docker rm -f dev-new && docker start dev（dev 的重启策略现在是 unless-stopped，原来是 always 的话再执行 '
                      'docker update --restart=always dev）', result.stderr)
        # Cut off once the old container had given up its policy: the advice says how to give it back.
        self.host.docker('update', '--restart=no', 'dev')
        result = self.host.run()
        self.assertIn('不要它就执行：docker rm -f dev-new && docker start dev（dev 的重启策略现在是 no，原来是 always 的话再执行 '
                      'docker update --restart=always dev）', result.stderr)
        # Cut off after the old container stepped aside: keeping the new one makes it the only one to start.
        self.host.docker('rename', 'dev', 'dev-20261207T000000Z')
        result = self.host.run()
        self.assertEqual(result.returncode, 1)
        keep = re.search(r'保留它：(.*)；不要它', result.stderr)[1]
        image = self.host.box('dev-new')['Image']
        self.assertEqual(keep, f'docker rename dev-new dev && docker update --restart=always dev && '
                               f'docker tag {image[len("sha256:"):]} {REPO}:checked')
        self.assertEqual(sorted(self.host.boxes()), ['dev-20261207T000000Z', 'dev-new'])
        kept = self.host.shell(keep)
        self.assertEqual(kept.returncode, 0, kept.stderr)
        self.assertEqual(self.host.tags()[f'{REPO}:checked'], image)
        policies = {name: box['HostConfig']['RestartPolicy']['Name'] for name, box in self.host.boxes().items()}
        self.assertEqual(policies, {'dev': 'always', 'dev-20261207T000000Z': 'no'})
        # Or the other way: the old container back under its name.
        self.host.forget_calls()
        fixed = self.host.shell('docker rm -f dev && docker rename dev-20261207T000000Z dev && '
                                'docker update --restart=always dev && docker start dev')
        self.assertEqual(fixed.returncode, 0, fixed.stderr)
        self.assert_rebuilt(self.host.run())

    def test_nothing_changes_when_the_name_to_step_aside_to_is_taken(self):
        old_name, _, new = self.assert_rebuilt(self.host.run())
        for args in ([], ['--rollback', old_name]):
            with self.subTest(args):
                self.host.forget_calls()
                result = self.host.run(*args, FAKE_STAMP=old_name[len('dev-'):])
                self.assertEqual(result.returncode, 1)
                self.assertIn(f'已经有名为 {old_name} 的容器', result.stderr)
                self.assertFalse({'commit', 'stop', 'start', 'rename', 'update', 'rm'} & set(self.host.verbs()))
                dev = self.host.box('dev')
                self.assertEqual(dev['Id'], new['Id'])
                self.assertTrue(dev['State']['Running'])

    def test_every_failure_and_every_signal_ends_rebuilt_or_as_before(self):
        count_root = tempfile.TemporaryDirectory()
        self.addCleanup(count_root.cleanup)
        counting = Rehearsal(count_root.name)
        self.assertEqual(counting.run(CHANGE_AFTER_COMMIT='/root/.bashrc').returncode, 0)
        calls = counting.calls()

        def attempt(case):
            index, kind = case
            with tempfile.TemporaryDirectory() as directory:
                host = Rehearsal(directory)
                result = host.run(FAULT=f'{index} {kind}', CHANGE_AFTER_COMMIT='/root/.bashrc')
                kept = sorted(path.name for path in (host.home / 'docker-tun-backup').iterdir()
                              if path.suffix != '.log')
                return case, result, host.boxes(), host.tags(), kept

        stopped = [call[0] for call in calls].index('stop')                             # the swap begins
        accepted = calls.index(next(call for call in calls if call[0] == 'update'))     # the settle begins
        cases = [(index, kind) for index in range(len(calls)) for kind in ('fail', 'late', 'signal')]
        with ThreadPoolExecutor(8) as pool:
            outcomes = list(pool.map(attempt, cases))
        for (index, kind), result, boxes, tags, kept in outcomes:
            call = calls[index]
            with self.subTest(call=index, what=' '.join(call[:2]), kind=kind):
                if kind == 'signal' and index >= accepted:      # the new container passed: the swap goes through
                    self.assertEqual(result.returncode, 0, result.stderr)
                if call[0] == 'exec' and call[4:5] and call[4].startswith('{ find') and kind != 'signal':
                    self.assertIn('没能列出快照', result.stdout, result.stderr)
                running = [name for name, box in boxes.items() if box['State']['Running']]
                self.assertEqual(running, ['dev'], result.stderr)
                dev = boxes.pop('dev')
                self.assertEqual(dev['HostConfig']['RestartPolicy']['Name'], 'always', result.stderr)
                if call[:2] != ['image', 'rm']:
                    self.assertEqual([tag for tag in tags if 'rebuild-' in tag], [], result.stderr)
                if result.returncode:
                    # Not replaced: the old container and :checked as before; a new one that ran is kept, stopped.
                    # Neither the listing nor when the old one stood aside is kept: no swap happened.
                    self.assertEqual(kept, [], result.stderr)
                    self.assertEqual(dev['Id'], self.host.old_id, result.stderr)
                    self.assertEqual(tags[f'{REPO}:checked'], OLD_IMAGE, result.stderr)
                    for name, box in boxes.items():
                        self.assertRegex(name, r'^dev-failed-\d{8}T\d{6}Z$', result.stderr)
                        self.assertEqual(box['HostConfig']['RestartPolicy']['Name'], 'no', result.stderr)
                    if kind == 'signal':
                        self.assertEqual(result.returncode, 143, result.stderr)
                        self.assertIn('收到 SIGTERM（Ctrl-C、终端断开或 kill）', result.stderr)
                    if index >= stopped:
                        self.assertRegex(result.stderr, r'原来的 dev 已经回来，在运行|没能完全换回。请执行：')
                    elif kind == 'signal':
                        self.assertIn('停了下来，现有容器没有改动', result.stderr)
                else:
                    self.assertNotEqual(dev['Id'], self.host.old_id, result.stderr)
                    (name, old), = boxes.items()
                    self.assertRegex(name, r'^dev-\d{8}T\d{6}Z$')
                    self.assertEqual(old['Id'], self.host.old_id)
                    self.assertFalse(old['State']['Running'])
                    self.assertEqual(old['HostConfig']['RestartPolicy']['Name'], 'no')
                    self.assertIn(f'{name}.retired', kept, result.stderr)
                    if call[0] == 'tag' and kind != 'signal':
                        self.assertIn('没能给新镜像打上 :checked 标签', result.stderr)
                        self.assertIn('（:checked 没有改指，见上面的命令）', result.stdout)
                    else:
                        self.assertIn(f'（{REPO}:checked）', result.stdout)
                    if call[0] != 'tag' or kind != 'fail':
                        self.assertEqual(dev['Image'], tags[f'{REPO}:checked'], result.stderr)

    def test_a_run_killed_outright_leaves_no_second_container_that_starts_with_docker(self):
        # No finish runs. Whichever step was cut, only the container under the name keeps a restart policy: when
        # Docker or the host restarts, the other one does not start and take the ports.
        with tempfile.TemporaryDirectory() as directory:
            counting = Rehearsal(directory)
            self.assertEqual(counting.run().returncode, 0)
            calls = counting.calls()
        first = [call[0] for call in calls].index('stop')

        def attempt(index):
            with tempfile.TemporaryDirectory() as directory:
                host = Rehearsal(directory)
                result = host.run(FAULT=f'{index} kill', tidy=False)
                return index, result, host.boxes()

        with ThreadPoolExecutor(8) as pool:
            outcomes = list(pool.map(attempt, range(first, len(calls))))
        for index, result, boxes in outcomes:
            with self.subTest(call=index, what=' '.join(calls[index][:2])):
                self.assertEqual(result.returncode, -signal.SIGKILL)
                restarting = [name for name, box in boxes.items() if box['HostConfig']['RestartPolicy']['Name'] != 'no']
                self.assertIn(restarting, ([], ['dev']), boxes.keys())

    def test_a_run_killed_outright_during_the_swap_leaves_its_listing_and_once_accepted_the_time(self):
        # The listing of what changed after the snapshot is kept before the swap; once the new container passed,
        # when the old one stood aside is kept too, before the names change. A kill -9 or a power cut loses neither.
        with tempfile.TemporaryDirectory() as directory:
            counting = Rehearsal(directory)
            self.assertEqual(counting.run(CHANGE_AFTER_COMMIT='/root/.bashrc').returncode, 0)
            calls = counting.calls()
            settle = calls.index(['update', '--restart=no', counting.old_id])
        first = [call[0] for call in calls].index('stop')

        def attempt(index):
            with tempfile.TemporaryDirectory() as directory:
                host = Rehearsal(directory)
                result = host.run(FAULT=f'{index} kill', CHANGE_AFTER_COMMIT='/root/.bashrc', tidy=False)
                backups = host.home / 'docker-tun-backup'
                listing = backups / 'dev-20261207T000001Z.changed'
                records = {path.suffix: path.read_text() for path in backups.glob('dev-20261207T000001Z.reti*')}
                box = host.box('dev-new') or host.box('dev')
                listed = listing.read_text() if listing.exists() else None
                host.run('--check', tidy=False)                 # the next run sorts the record out
                after = {path.suffix: path.read_text() for path in backups.glob('dev-20261207T000001Z.reti*')}
                aside = host.box('dev-20261207T000001Z')
                if host.box('dev-new'):                         # not kept after all: its record goes with it
                    host.docker('rm', '-f', 'dev-new')
                    host.run('--check', tidy=False)
                dropped = {path.suffix: path.read_text() for path in backups.glob('dev-20261207T000001Z.reti*')}
                return (index, result, listed, records, after, dropped, aside and aside['Id'], host.old_id,
                        box and box['Id'])

        with ThreadPoolExecutor(8) as pool:
            outcomes = list(pool.map(attempt, range(first, len(calls))))
        for index, result, listing, records, after, dropped, aside_id, old_id, new_id in outcomes:
            with self.subTest(call=index, what=' '.join(calls[index][:2])):
                self.assertEqual(result.returncode, -signal.SIGKILL)
                self.assertEqual(listing, '/root/.bashrc\n')
                if index >= settle:
                    # Written before the names change; named .retired once the old container has stepped aside, or
                    # by the next run where the cut fell between; where the old one never did, kept by it while the
                    # new container is there (keeping that one names the old one so), and dropped once it is gone.
                    record, = records.values()
                    self.assertRegex(record, rf'^{old_id} \d+ \d{{4}}-\d\d-\d\d \d\d:\d\d:\d\d UTC\n{new_id}\n\n\d+ listed\n$')
                    self.assertEqual(list(records), ['.retired'] if index > settle + 1 else ['.retiring'])
                    self.assertEqual(after, {'.retired': record} if aside_id == old_id else {'.retiring': record})
                    self.assertEqual(dropped, {'.retired': record} if aside_id == old_id else {})
                    self.assertEqual(aside_id is not None, index > settle)
                else:
                    self.assertEqual(records, {})

    def test_every_failure_during_a_put_back_is_reported_with_its_fix(self):
        # The new container fails; the settle fails before, or after, the old container gave up its policy; or its
        # last step is done but reported failed, so that the new container already has the policy of the old one.
        with tempfile.TemporaryDirectory() as directory:
            counting = Rehearsal(directory)
            self.assertEqual(counting.run().returncode, 0)
            calls = counting.calls()
            last_update = len(calls) - 1 - [call[0] for call in calls][::-1].index('update')
        scenarios = {'acceptance': {'NEW_STATUS': '1'}, 'names': {'FAIL': 'rename 1'}, 'policies': {'FAIL': 'update 1'},
                     'applied': {'FAULT': f'{last_update} late'}}
        cases = []
        for scenario, env in scenarios.items():
            with tempfile.TemporaryDirectory() as directory:
                counting = Rehearsal(directory)
                result = counting.run(**env)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn('原来的 dev 已经回来，在运行', result.stderr)
                cases += [(scenario, index) for index in range(len(counting.calls()))]

        def attempt(case):
            scenario, index = case
            with tempfile.TemporaryDirectory() as directory:
                host = Rehearsal(directory)
                env = dict(scenarios[scenario])
                env['FAULT'] = ','.join(filter(None, (env.get('FAULT'), f'{index} fail')))
                result = host.run(**env)
                hint = re.search(r'没能完全换回。请执行：(.*)', result.stderr)
                fixed = host.shell(hint[1]) if hint else None
                return case, result, fixed, host.boxes(), host.tags(), host.old_id

        with ThreadPoolExecutor(8) as pool:
            outcomes = list(pool.map(attempt, cases))
        for case, result, fixed, boxes, tags, old_id in outcomes:
            with self.subTest(case):
                report = result.stderr + (fixed.stderr if fixed else '')
                self.assertEqual(result.returncode, 1, report)
                if fixed:
                    self.assertEqual(fixed.returncode, 0, report)
                dev = boxes.pop('dev')
                self.assertEqual(dev['Id'], old_id, report)
                self.assertTrue(dev['State']['Running'], report)
                self.assertEqual(dev['HostConfig']['RestartPolicy']['Name'], 'always', report)
                for name, box in boxes.items():
                    self.assertRegex(name, r'^dev-failed-\d{8}T\d{6}Z$|^dev-new$', report)
                    self.assertFalse(box['State']['Running'], report)
                    self.assertEqual(box['HostConfig']['RestartPolicy']['Name'], 'no', report)
                self.assertEqual(tags[f'{REPO}:checked'], OLD_IMAGE, report)

    def test_a_ctrl_c_while_the_new_container_starts_lets_the_start_finish_and_then_puts_back(self):
        # Each docker call of the swap runs in a session of its own: the Ctrl-C reaches the script only, which
        # acts once the call has returned, instead of leaving a start that the daemon carries out after the put-back.
        host = self.host
        process = subprocess.Popen(['bash', str(host.source / 'rebuild.sh'), '--name', 'dev'], text=True,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   env={**host.env, 'SLOW_START': '1'}, start_new_session=True)
        try:
            deadline = time.monotonic() + 60
            while not (host.root / 'in-flight').exists():
                self.assertLess(time.monotonic(), deadline)
                self.assertIsNone(process.poll())
                time.sleep(0.01)
            os.killpg(process.pid, signal.SIGINT)
            stdout, stderr = process.communicate(timeout=120)
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
        host.quiet()
        self.assertEqual(process.returncode, 130, stderr)
        self.assert_untouched(Result(process.returncode, stdout, stderr), failed_kept=True)

    def test_a_ctrl_c_to_the_whole_terminal_spares_the_log_and_after_the_acceptance_the_swap(self):
        with tempfile.TemporaryDirectory() as directory:
            counting = Rehearsal(directory)
            self.assertEqual(counting.run().returncode, 0)
            verbs = counting.verbs()
        started, accepted = verbs.index('start'), verbs.index('update')
        result = self.host.run(FAULT=f'{started} ctrl-c', session=True)
        self.assertEqual(result.returncode, 130, result.stderr)
        self.assert_untouched(result, failed_kept=True)
        for report in ('收到 SIGINT（Ctrl-C、终端断开或 kill），替换没有完成', '原来的 dev 已经回来，在运行，docker-tun-status 通过',
                       '没有验收完的新容器停着保留：dev-failed-'):
            self.assertIn(report, result.stderr)
            self.assertIn(report, self.host.logs()[-1].read_text())
        self.setUp()
        result = self.host.run(FAULT=f'{accepted} ctrl-c', session=True)
        self.assert_rebuilt(result)
        self.assertIn('替换完成', result.stdout)
        self.assertIn('替换完成', self.host.logs()[-1].read_text())

    def test_a_ctrl_c_in_the_middle_of_a_call_of_the_swap_does_not_reach_it(self):
        # Each call of the swap runs in a session of its own: a client that a Ctrl-C would end mid-request (as a
        # docker CLI with a handler of its own may) is not in the terminal's process group.
        with tempfile.TemporaryDirectory() as directory:
            counting = Rehearsal(directory)
            self.assertEqual(counting.run().returncode, 0)
            verbs = counting.verbs()
        settle = verbs.index('update')
        for index in range(settle, settle + 4):
            with self.subTest(verbs[index]):
                self.setUp()
                result = self.host.run(FAULT=f'{index} ctrl-c-during', session=True)
                self.assert_rebuilt(result)
                self.assertIn('替换完成', result.stdout)
        # The start of the new container completes; the Ctrl-C then puts the old one back.
        self.setUp()
        result = self.host.run(FAULT=f'{verbs.index("start")} ctrl-c-during', session=True)
        self.assertEqual(result.returncode, 130, result.stderr)
        self.assert_untouched(result, failed_kept=True)
        (failed, box), = [(name, box) for name, box in self.host.boxes().items() if name != 'dev']
        self.assertEqual(box['attrs']['starts'], 1)

    def test_a_ctrl_c_during_the_snapshot_waits_for_it_and_leaves_no_image(self):
        # Docker finishes a commit or an import, and tags it, without its client. The script waits for it, then
        # removes it.
        for verb, options in (('commit', []), ('import', ['--flatten'])):
            with self.subTest(verb):
                self.setUp()
                host = self.host
                process = subprocess.Popen(['bash', str(host.source / 'rebuild.sh'), '--name', 'dev', *options],
                                           text=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                           stderr=subprocess.PIPE, env={**host.env, 'SLOW_VERB': verb},
                                           start_new_session=True)
                try:
                    deadline = time.monotonic() + 60
                    while not (host.root / 'slow-client').exists():
                        self.assertLess(time.monotonic(), deadline)
                        self.assertIsNone(process.poll())
                        time.sleep(0.01)
                    client = int((host.root / 'slow-client').read_text())
                    os.killpg(process.pid, signal.SIGINT)
                    deadline = time.monotonic() + 2
                    while Path(f'/proc/{client}').exists() and time.monotonic() < deadline:
                        time.sleep(0.01)
                    if not Path(f'/proc/{client}').exists():
                        process.wait(timeout=60)        # a client that went: the script is done before the daemon
                    (host.root / 'slow-go').touch()
                    stdout, stderr = process.communicate(timeout=120)
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.communicate()
                host.quiet()
                self.assertEqual(process.returncode, 130, stderr)
                self.assertIn('收到 SIGINT（Ctrl-C、终端断开或 kill），停了下来，现有容器没有改动', stderr)
                self.assertIn('这时按 Ctrl-C 也要等快照做完才停', stdout)
                self.assert_untouched(Result(process.returncode, stdout, stderr))
                self.assertEqual(len(host.state()['images']), 1)

    def test_a_terminal_that_goes_away_during_the_swap_leaves_the_outcome_in_the_log(self):
        host = self.host
        master, terminal = pty.openpty()

        def controlled():
            os.setsid()
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)

        process = subprocess.Popen(['bash', str(host.source / 'rebuild.sh'), '--name', 'dev'], stdin=terminal,
                                   stdout=terminal, stderr=terminal, preexec_fn=controlled,
                                   env={**host.env, 'SLOW_START': '1'})
        os.close(terminal)
        try:
            os.set_blocking(master, False)
            deadline = time.monotonic() + 60
            while not (host.root / 'in-flight').exists():
                self.assertLess(time.monotonic(), deadline)
                self.assertIsNone(process.poll())
                try:
                    os.read(master, 65536)
                except BlockingIOError:
                    time.sleep(0.01)
            os.close(master)                    # the terminal goes: SIGHUP to its foreground process group
            master = None
            process.wait(timeout=120)
        finally:
            if master is not None:
                os.close(master)
            if process.poll() is None:
                process.kill()
                process.wait()
        host.quiet()
        self.assertEqual(process.returncode, 129)
        log = host.logs()[-1].read_text()
        self.assert_untouched(Result(process.returncode, log, log), failed_kept=True)
        for line in ('收到 SIGHUP（Ctrl-C、终端断开或 kill），替换没有完成', '原来的 dev 已经回来，在运行，docker-tun-status 通过'):
            self.assertIn(line, log)

    def test_a_ctrl_z_does_not_stop_the_swap_half_way(self):
        # A shell with job control runs the script in a process group of its own, in the shell's session; a Ctrl-Z
        # goes to that group. Such a group is not orphaned, so the kernel stops what does not ignore the signal (in
        # a new session, as with start_new_session, it would not: this checks that first). Not covered: SIGTTOU,
        # which the log's tee also ignores, stops a background writer only under stty tostop.
        def own_group():
            os.setpgid(0, 0)

        def stopped(group):
            """What of the process group a stop signal stops, within a moment (the script, or its loggers)."""
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                found = []
                for entry in Path('/proc').iterdir():
                    try:
                        fields = (entry / 'stat').read_text().rsplit(')', 1)[1].split()
                        if entry.name.isdigit() and fields[0] == 'T' and int(fields[2]) == group:
                            found.append((entry / 'cmdline').read_bytes().replace(b'\0', b' ').decode())
                    except (OSError, IndexError, ValueError):
                        continue
                if found:
                    return found
                time.sleep(0.01)
            return []

        control = subprocess.Popen(['sleep', '60'], preexec_fn=own_group)
        try:
            os.killpg(control.pid, signal.SIGTSTP)
            self.assertTrue(stopped(control.pid), 'a Ctrl-Z stops nothing here: this test would prove nothing')
        finally:
            control.kill()
            control.wait()
        host = self.host
        process = subprocess.Popen(['bash', str(host.source / 'rebuild.sh'), '--name', 'dev'], text=True,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   env={**host.env, 'SLOW_START': '1'}, preexec_fn=own_group)
        try:
            deadline = time.monotonic() + 60
            while not (host.root / 'in-flight').exists():
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.01)
            os.killpg(process.pid, signal.SIGTSTP)
            self.assertEqual(stopped(process.pid), [], 'stopped half way through the swap')
            stdout, stderr = process.communicate(timeout=60)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGCONT)
                process.kill()
                process.communicate()
        self.assert_rebuilt(Result(process.returncode, stdout, stderr))

    def test_a_stop_the_client_gave_up_on_is_waited_out_before_the_old_container_starts_again(self):
        # Starting a container that is still stopping does nothing; the put-back stops it first, which waits.
        result = self.host.run(STOP_DETACH='0')
        self.host.quiet()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('原来的 dev 已经回来，在运行', result.stderr)
        self.assert_untouched(result)

    def test_a_put_back_that_cannot_finish_says_what_to_do(self):
        # The new container fails, and the old one then does not start.
        result = self.host.run(NEW_STATUS='1', FAIL='start 1')
        self.assertEqual(result.returncode, 1)
        command = re.search(r'没能完全换回。请执行：(.*)', result.stderr)[1]
        self.assertEqual(command, f'docker start {self.host.old_id[:12]}')
        fixed = self.host.shell(command)
        self.assertEqual(fixed.returncode, 0, fixed.stderr)
        self.assert_untouched(result, failed_kept=True)

    def test_rollback_swaps_back_and_forth(self):
        old_name, _, new = self.assert_rebuilt(self.host.run())
        back = self.host.run('--rollback', old_name)
        self.assertEqual(back.returncode, 0, back.stderr)
        boxes = self.host.boxes()
        dev = boxes.pop('dev')
        self.assertEqual(dev['Id'], self.host.old_id)
        self.assertTrue(dev['State']['Running'])
        self.assertEqual(dev['HostConfig']['RestartPolicy']['Name'], 'always')
        (aside, rebuilt), = boxes.items()
        self.assertRegex(aside, r'^dev-\d{8}T\d{6}Z$')
        self.assertEqual(rebuilt['Id'], new['Id'])
        self.assertFalse(rebuilt['State']['Running'])
        self.assertEqual(rebuilt['HostConfig']['RestartPolicy']['Name'], 'no')
        self.assertEqual(self.host.tags()[f'{REPO}:checked'], OLD_IMAGE)
        self.assertIn(f'--rollback {aside}', back.stdout)
        forth = self.host.run('--rollback', aside)
        self.assertEqual(forth.returncode, 0, forth.stderr)
        self.assertEqual(self.host.box('dev')['Id'], new['Id'])
        self.assertEqual(self.host.tags()[f'{REPO}:checked'], new['Image'])

    def test_a_rollback_lists_what_the_container_it_replaces_changed(self):
        old_name, _, new = self.assert_rebuilt(self.host.run())
        stopped = self.host.box(old_name)['State']['FinishedAt']
        self.host.edit('dev', '/etc/shadow', 'dev:$6$new:1::::::\n')
        result = self.host.run('--rollback', old_name)
        self.assertEqual(result.returncode, 0, result.stderr)
        aside, = [name for name in self.host.boxes() if name != 'dev']
        listing = self.host.home / 'docker-tun-backup' / f'{aside}.changed'
        self.assertEqual(listing.read_text(), '/etc/shadow\n')
        self.assertIn(f'列出现在的 dev 自 {stopped[:10]} {stopped[11:19]} UTC（{old_name} 退下时记下的时刻）起在家目录以外改过的文件',
                      result.stdout)
        self.assertIn(f'自 {stopped[:10]} {stopped[11:19]} UTC（dev 先前退下时记下的时刻）起，换下的容器在家目录以外改过 1 个文件或目录',
                      result.stdout)
        self.assertIn(f'dev 里没有这些改动，清单：{listing}', result.stdout)
        # Back again: the container now coming back had stopped just now; nothing changed since.
        forth = self.host.run('--rollback', aside)
        self.assertEqual(forth.returncode, 0, forth.stderr)
        self.assertIn('换下的容器在家目录以外没有改过文件', forth.stdout)
        # A current container that does not run cannot be listed.
        self.host.docker('stop', 'dev')
        again, = [name for name in self.host.boxes() if name != 'dev']
        result = self.host.run('--rollback', again)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('换下的容器之前没有运行，没有列出它改过的文件', result.stdout)

    def test_a_rollback_lists_from_when_the_kept_container_stood_aside_however_it_ran_since(self):
        old_name, _, _ = self.assert_rebuilt(self.host.run())
        backups = self.host.home / 'docker-tun-backup'
        record = (backups / f'{old_name}.retired').read_text().splitlines()
        self.assertEqual(record[1:3], [self.host.box('dev')['Id'], ''])    # the new one never stood aside
        self.assertRegex(record[3], r'^\d+ listed$')                       # none found after the snapshot
        self.assertEqual(len(record), 4)
        record = record[0].split()
        self.assertEqual(record[0], self.host.old_id)
        stood = ' '.join(record[2:])
        self.host.edit('dev', '/etc/demo.conf', 'demo\n')
        # A first try that does not pass stops the kept container again: Docker's stop time moves.
        self.host.change(old_name, lambda box: box['attrs'].update(status=1))
        self.assertEqual(self.host.run('--rollback', old_name).returncode, 1)
        moved = self.host.box(old_name)['State']['FinishedAt']
        self.assertNotEqual(f'{moved[:10]} {moved[11:19]} UTC', stood)
        self.host.change(old_name, lambda box: box['attrs'].update(status=0))
        result = self.host.run('--rollback', old_name)
        self.assertEqual(result.returncode, 0, result.stderr)
        aside, = [name for name in self.host.boxes() if name != 'dev']
        self.assertIn(f'自 {stood}（dev 先前退下时记下的时刻）起，换下的容器在家目录以外改过 1 个文件或目录', result.stdout)
        self.assertEqual((backups / f'{aside}.changed').read_text(), '/etc/demo.conf\n')
        self.assertFalse((backups / f'{old_name}.retired').exists())      # that name is gone
        self.assertEqual((backups / f'{aside}.retired').read_text().split()[0], self.host.box(aside)['Id'])
        # Without the record: Docker's stop time, where the kept container has not run since it stood aside.
        self.setUp()
        old_name, _, _ = self.assert_rebuilt(self.host.run())
        backups = self.host.home / 'docker-tun-backup'
        (backups / f'{old_name}.retired').unlink()
        self.host.edit('dev', '/etc/demo.conf', 'demo\n')
        result = self.host.run('--rollback', old_name)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f'（{old_name} 最后停下的时刻）起在家目录以外改过的文件', result.stdout)
        self.assertIn('（dev 换上之前最后停下的时刻）起，换下的容器在家目录以外改过 1 个文件或目录', result.stdout)
        # A record of another container is not taken.
        self.setUp()
        old_name, _, _ = self.assert_rebuilt(self.host.run())
        backups = self.host.home / 'docker-tun-backup'
        (backups / f'{old_name}.retired').write_text('0123456789ab 1796601601 2026-12-07 00:00:01 UTC\n')
        self.host.edit('dev', '/etc/demo.conf', 'demo\n')
        result = self.host.run('--rollback', old_name)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('00:00:01 UTC', result.stdout)
        self.assertIn('换下的容器在家目录以外改过 1 个文件或目录', result.stdout)
        # Nor a stop time that moved: the kept container ran after the time in its name.
        self.setUp()
        old_name, _, _ = self.assert_rebuilt(self.host.run())
        backups = self.host.home / 'docker-tun-backup'
        (backups / f'{old_name}.retired').unlink()
        self.host.edit('dev', '/etc/demo.conf', 'demo\n')
        for verb, box in (('stop', 'dev'), ('start', old_name), ('stop', old_name), ('start', 'dev')):
            self.host.docker(verb, box)
        started = self.host.box(old_name)['State']['StartedAt']
        result = self.host.run('--rollback', old_name)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f'dev 先前退下之后又启动过（最近一次在 {started[:10]} {started[11:19]} UTC），读不出它是什么时候退下的，'
                      '没有列出换下的容器改过的文件', result.stdout)
        self.assertNotIn('没有改过', result.stdout)
        self.assertFalse(list(backups.glob('*.changed')))

    def test_a_rollback_from_a_container_already_stopped_records_when_it_stopped(self):
        # dev stopped by hand, then rolled back from: the record says when dev stopped, not when the rollback ran. Where
        # the kept container ran meanwhile, it says apart when that one stood aside (Docker keeps its last start only),
        # and the way back lists what the kept container changed since: from then, or earlier where it gave way then.
        old_name, _, _ = self.assert_rebuilt(self.host.run())
        backups = self.host.home / 'docker-tun-backup'
        stood = ' '.join((backups / f'{old_name}.retired').read_text().splitlines()[0].split()[2:])
        self.host.docker('stop', 'dev')
        stopped = self.host.box('dev')['State']['FinishedAt']
        stopped = f'{stopped[:10]} {stopped[11:19]} UTC'
        self.assertNotEqual(stopped, stood)
        with tempfile.TemporaryDirectory() as directory:     # the kept container not run by hand, in a copy
            copy = Rehearsal(directory)
            copy.take(self.host)
            result = copy.run('--rollback', old_name)
            self.assertEqual(result.returncode, 0, result.stderr)
            aside, = [name for name in copy.boxes() if name != 'dev']
            record = (copy.home / 'docker-tun-backup' / f'{aside}.retired').read_text().splitlines()[0].split()
            self.assertEqual(' '.join(record[2:]), stopped)
        self.host.docker('start', old_name)
        self.host.edit(old_name, '/etc/apt/sources.list.d/team.list', 'deb http://example.invalid/ stable main\n')
        self.host.edit(old_name, '/etc/motd', 'later\n')       # a few seconds on, so that "now" differs
        self.host.docker('stop', old_name)                     # and restarted: its start says less than dev's stop
        self.host.docker('start', old_name)
        result = self.host.run('--rollback', old_name)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('换下的容器之前没有运行，没有列出它改过的文件', result.stdout)
        aside, = [name for name in self.host.boxes() if name != 'dev']
        record = (backups / f'{aside}.retired').read_text().splitlines()
        self.assertEqual(' '.join(record[0].split()[2:]), stopped)
        self.assertEqual((record[1], ' '.join(record[2].split()[1:])), (self.host.old_id, stood))
        result = self.host.run('--rollback', aside)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f'自 {stood}（dev 当初从换下的容器接过名字的时刻）起，换下的容器在家目录以外改过 2 个文件或目录',
                      result.stdout)

    def test_a_rollback_cut_off_while_the_kept_container_served_lists_what_it_changed_then(self):
        # kill -9 while the kept container is on trial: it runs on under its dated name and may serve. Run again,
        # the rollback says where the listing of the run cut off is; and the way back lists from when the kept
        # container started, whether the current one was still stopped or Docker had started it again.
        def prepared(directory):
            host = Rehearsal(directory)
            self.assertEqual(host.run().returncode, 0)
            aside, = [name for name in host.boxes() if name != 'dev']
            host.edit('dev', '/etc/added-in-new.conf', 'new\n')
            host.forget_calls()
            return host, aside

        with tempfile.TemporaryDirectory() as directory:
            counting, aside = prepared(directory)
            self.assertEqual(counting.run('--rollback', aside).returncode, 0)
            trial = counting.calls().index(['exec', counting.old_id, 'docker-tun-status'])
        for power_cut in (False, True):
            with self.subTest(power_cut=power_cut), tempfile.TemporaryDirectory() as directory:
                host, aside = prepared(directory)
                backups = host.home / 'docker-tun-backup'
                result = host.run('--rollback', aside, FAULT=f'{trial} kill', tidy=False)
                self.assertEqual(result.returncode, -signal.SIGKILL)
                self.assertTrue(host.box(aside)['State']['Running'])
                orphan, = backups.glob('*.changed')
                self.assertEqual(orphan.read_text(), '/etc/added-in-new.conf\n')
                host.edit(aside, '/etc/done-in-old-meanwhile.conf', 'meanwhile\n')
                if power_cut:       # everything stops; Docker starts what has policy always: dev
                    for name, box in host.boxes().items():
                        if box['State']['Running']:
                            host.docker('stop', name)
                    host.docker('start', 'dev')
                host.edit('dev' if power_cut else aside, '/etc/motd', 'later\n')
                result = host.run('--rollback', aside)
                self.assertEqual(result.returncode, 0, result.stderr)
                if not power_cut:
                    self.assertIn(f'换下的容器之前没有运行，没有列出它改过的文件；先前的换回若在停下它之后被 kill -9 打断，'
                                  f'那次列出的清单在 {backups}，以那次运行的时间命名。', result.stdout)
                back, = [name for name in host.boxes() if name != 'dev']
                result = host.run('--rollback', back)
                self.assertEqual(result.returncode, 0, result.stderr)
                listed = (backups / f'{sorted(name for name in host.boxes() if name != "dev")[0]}.changed').read_text()
                self.assertIn('/etc/done-in-old-meanwhile.conf\n', listed)

    def test_a_rollback_cut_off_after_the_name_changed_hands_is_finished_by_running_it_again(self):
        # kill -9 once the kept container has the name, a power cut after it or not: run again, the same rollback finds
        # it under the name by its record and does what is left; then it says where the container set aside is.
        def prepared(directory, lone, policy='always'):
            host = Rehearsal(directory)
            if policy != 'always':
                host.docker('update', f'--restart={policy}', 'dev')
            self.assertEqual(host.run().returncode, 0)
            aside, = [name for name in host.boxes() if name != 'dev']
            host.edit('dev', '/etc/added-in-new.conf', 'new\n')
            if lone:
                host.docker('rm', '-f', 'dev')
            host.forget_calls()
            return host, aside

        renamed_at = {}
        for lone in (False, True):
            with tempfile.TemporaryDirectory() as directory:
                counting, aside = prepared(directory, lone)
                self.assertEqual(counting.run('--rollback', aside).returncode, 0)
                calls = counting.calls()
                renamed = renamed_at[lone] = calls.index(['rename', counting.old_id, 'dev'])

            def attempt(plan, lone=lone):
                index, power_cut = plan
                with tempfile.TemporaryDirectory() as directory:
                    host, aside = prepared(directory, lone)
                    first = host.run('--rollback', aside, FAULT=f'{index} kill', tidy=False)
                    where = host.home / 'docker-tun-backup'
                    cut = (where / f'{aside}.retired').exists()
                    if power_cut:
                        power_cut_on(host)
                    again = host.run('--rollback', aside)
                    once_more = host.run('--rollback', aside)
                    backups = sorted(path.name for path in where.iterdir())
                    return (plan, aside, first, cut, again, once_more, host.boxes(), host.tags(), host.old_id, where,
                            backups)

            plans = [(index, power_cut) for index in range(renamed, len(calls)) for power_cut in (False, True)]
            with ThreadPoolExecutor(8) as pool:
                outcomes = list(pool.map(attempt, plans))
            self.assertTrue(outcomes[0][3])                 # cut right after the rename: the record still in use
            for (index, power_cut), aside, first, cut, again, once_more, boxes, tags, old_id, where, backups in outcomes:
                with self.subTest(lone=lone, call=index, what=' '.join(calls[index][:2]), power_cut=power_cut):
                    report = again.stdout + again.stderr
                    self.assertEqual(first.returncode, -signal.SIGKILL)
                    self.assertEqual(again.returncode, 0, report)
                    self.assertRegex(again.stdout, (rf'补完了上次没有完成的换回：dev 现在是 {aside}' if cut else
                                                    rf'换回 {aside} 早已完成：dev 就是它') +
                                                   rf'（容器 {old_id[:12]}），通过 docker-tun-status，重启策略 always；'
                                                   rf'{REPO}:checked 指向它的镜像。')
                    dev = boxes['dev']
                    self.assertEqual((dev['Id'], dev['State']['Running'], dev['HostConfig']['RestartPolicy']['Name']),
                                     (old_id, True, 'always'), report)
                    self.assertEqual(tags[f'{REPO}:checked'], OLD_IMAGE, report)
                    restarting = [name for name, box in boxes.items() if box['HostConfig']['RestartPolicy']['Name'] != 'no']
                    self.assertEqual(restarting, ['dev'], report)
                    self.assertIn(f'{aside}.returned', backups)
                    self.assertNotIn(f'{aside}.retired', backups)
                    if lone:
                        self.assertNotIn('换下的容器', again.stdout)
                    else:
                        former, = [name for name in boxes if name != 'dev']
                        self.assertIn(f'换下的容器停着保留：{former}。再换回去：', again.stdout)
                        self.assertRegex(again.stdout, said_listed(where / (former + '.changed')))
                    self.assertEqual(once_more.returncode, 0, once_more.stderr)
                    self.assertIn(f'换回 {aside} 早已完成：dev 就是它', once_more.stdout)

        # After a power cut the container set aside was started by hand: it holds the ports. Nothing changes; the
        # finish says how to go on, or to use that one.
        with tempfile.TemporaryDirectory() as directory:
            host, aside = prepared(directory, False)
            self.assertEqual(host.run('--rollback', aside, FAULT=f'{renamed_at[False]} kill', tidy=False).returncode,
                             -signal.SIGKILL)
            power_cut_on(host)
            former, = [name for name in host.boxes() if name != 'dev']
            host.docker('start', former)
            result = host.run('--rollback', aside)
            self.assertEqual(result.returncode, 1)
            self.assertIn(f'以前重建留下的 {former} 在运行，占着端口，可能正替 dev 服务', result.stderr)
            way = re.search(rf'要换回 {aside}：先 docker stop {former}，再运行本命令；要改用它：(.*)$', result.stderr, re.M)
            self.assertIsNotNone(way, result.stderr)
            dev = host.box('dev')
            self.assertEqual((dev['State']['Running'], dev['HostConfig']['RestartPolicy']['Name']), (False, 'no'))
            host.docker('stop', former)
            again = host.run('--rollback', aside)
            self.assertEqual(again.returncode, 0, again.stderr)
            self.assertIn(f'补完了上次没有完成的换回：dev 现在是 {aside}', again.stdout)
            self.assertTrue(host.box('dev')['State']['Running'])

        # The container stops again during its status check: no container serves. The way back to the one set aside
        # comes first; then where to look, and how to try again.
        with tempfile.TemporaryDirectory() as directory:
            host, aside = prepared(directory, False)
            self.assertEqual(host.run('--rollback', aside, FAULT=f'{renamed_at[False]} kill', tidy=False).returncode,
                             -signal.SIGKILL)
            former, = [name for name in host.boxes() if name != 'dev']
            host.change('dev', lambda box: box['attrs'].update(dies=1))
            result = host.run('--rollback', aside)
            self.assertEqual(result.returncode, 1)
            self.assertFalse(host.box('dev')['State']['Running'])
            self.assertIn(f'dev（原 {aside}）启动后又停了下来，没有通过 docker-tun-status。原因见 docker logs --tail 50 dev。'
                          f'刚启动时 docker-tun-status 可能要过一会儿才通过。再试：docker start dev && '
                          f'docker exec dev docker-tun-status && docker tag {OLD_IMAGE[len("sha256:"):]} {REPO}:checked',
                          result.stderr)
            back = re.search(rf'换下的容器停着保留：{former}。再换回去：(.*)$', result.stdout, re.M)[1]
            done = host.shell(back)
            self.assertEqual(done.returncode, 0, done.stderr)
            dev = host.box('dev')
            self.assertEqual((dev['Name'], dev['State']['Running'], dev['HostConfig']['RestartPolicy']['Name']),
                             ('/dev', True, 'always'))
            self.assertNotEqual(dev['Id'], host.old_id)

        # The container fails its status check: the finish says so, and :checked stays where it was.
        with tempfile.TemporaryDirectory() as directory:
            host, aside = prepared(directory, False)
            self.assertEqual(host.run('--rollback', aside, FAULT=f'{renamed_at[False]} kill', tidy=False).returncode,
                             -signal.SIGKILL)
            checked = host.tags()[f'{REPO}:checked']
            host.change('dev', lambda box: box['attrs'].update(status=1))
            result = host.run('--rollback', aside)
            self.assertEqual(result.returncode, 1)
            self.assertIn('换下的容器停着保留：', result.stdout)
            self.assertIn(f'dev（原 {aside}）在运行，但 docker-tun-status 没有通过：docker exec dev docker-tun-status；'
                          f'通过之后 docker tag {OLD_IMAGE[len("sha256:"):]} {REPO}:checked', result.stderr)
            self.assertEqual(host.tags()[f'{REPO}:checked'], checked)
            self.assertNotEqual(checked, OLD_IMAGE)

        # The finish, where its own step fails (its policy, or its start after a power cut): as on the lone path, the
        # way back to the one set aside comes first, as none may serve; then all that is missing, as Docker reports it.
        with tempfile.TemporaryDirectory() as directory:
            host, aside = prepared(directory, False)
            self.assertEqual(host.run('--rollback', aside, FAULT=f'{renamed_at[False]} kill', tidy=False).returncode,
                             -signal.SIGKILL)
            former, = [name for name in host.boxes() if name != 'dev']
            checked = host.tags()[f'{REPO}:checked']
            for power_cut, step, missing, state in (
                    (True, 'update', 'docker update --restart=always dev && docker start dev && ', '重启策略 no、停着'),
                    (True, 'start', 'docker start dev && ', '重启策略 always、停着'),
                    (False, 'update', 'docker update --restart=always dev && ', '重启策略 no、在运行')):
                with self.subTest(finish=step, power_cut=power_cut), tempfile.TemporaryDirectory() as other:
                    copy = Rehearsal(other)
                    copy.take(host)
                    if power_cut:
                        power_cut_on(copy)
                    copy.forget_calls()
                    result = copy.run('--rollback', aside, FAIL=f'{step} 0')
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertIn(f'换下的容器停着保留：{former}。再换回去：', result.stdout)
                    self.assertRegex(result.stdout, said_listed(host.home / 'docker-tun-backup' / (former + '.changed')))
                    self.assertIn(f'没能把 {aside} 完全换成 dev（它现在名为 dev、{state}）。', result.stderr)
                    hint = re.search(r'请执行：(.*)', result.stderr)[1]
                    self.assertEqual(hint, f'{missing}docker exec dev docker-tun-status && '
                                           f'docker tag {OLD_IMAGE[len("sha256:"):]} {REPO}:checked')
                    self.assertEqual(copy.tags()[f'{REPO}:checked'], checked)
                    done = copy.shell(hint)
                    self.assertEqual(done.returncode, 0, done.stderr)
                    dev = copy.box('dev')
                    self.assertEqual((dev['Id'], dev['State']['Running'], dev['HostConfig']['RestartPolicy']['Name']),
                                     (host.old_id, True, 'always'))
                    self.assertEqual(copy.tags()[f'{REPO}:checked'], OLD_IMAGE)

        # Cut off between the renames: nothing holds the name, and the rollback run again gives it to the kept
        # container directly. Where that one fails its status check, or a step fails, no container may serve: the way
        # back to the one set aside comes first, with what that rollback said of what it changed.
        with tempfile.TemporaryDirectory() as directory:
            host, aside = prepared(directory, False)
            self.assertEqual(host.run('--rollback', aside, FAULT=f'{renamed_at[False] - 1} kill', tidy=False).returncode,
                             -signal.SIGKILL)
            self.assertNotIn('dev', host.boxes())
            former, = [name for name in host.boxes() if name != aside]
            with tempfile.TemporaryDirectory() as other:
                counting = Rehearsal(other)
                counting.take(host)
                counting.forget_calls()
                self.assertEqual(counting.run('--rollback', aside).returncode, 0)
                rename = counting.calls().index(['rename', host.old_id, 'dev'])
            for how in ('dies', 'status', 'rename'):
                with self.subTest(lone=how), tempfile.TemporaryDirectory() as other:
                    copy = Rehearsal(other)
                    copy.take(host)
                    copy.forget_calls()
                    if how == 'rename':
                        result = copy.run('--rollback', aside, FAULT=f'{rename} fail')
                    else:
                        copy.change(aside, lambda box: box['attrs'].update({how: 1}))
                        result = copy.run('--rollback', aside)
                    self.assertEqual(result.returncode, 1)
                    self.assertIn({'dies': f'dev（原 {aside}）启动后又停了下来，没有通过 docker-tun-status。',
                                   'status': f'dev（原 {aside}）在运行，但 docker-tun-status 没有通过',
                                   'rename': f'没能把 {aside} 完全换成 dev（它现在名为 {aside}、'}[how], result.stderr)
                    back = re.search(rf'换下的容器停着保留：{former}。再换回去：(.*)$', result.stdout, re.M)[1]
                    # Said as that rollback said it, where its listing was then (the copy moved it).
                    self.assertRegex(result.stdout, said_listed(host.home / 'docker-tun-backup' / (former + '.changed')))
                    if how != 'rename':
                        done = copy.shell(back)
                        self.assertEqual(done.returncode, 0, done.stderr)
                        dev = copy.box('dev')
                        self.assertEqual((dev['Id'], dev['State']['Running'], dev['HostConfig']['RestartPolicy']['Name']),
                                         (host.box(former)['Id'], True, 'always'))

        # A run in between that changes nothing, --check or one that stops short after a power cut, leaves the record to
        # the same rollback run again: that one finishes it, and says so.
        for power_cut in (False, True):
            with self.subTest(between='plain run after a power cut' if power_cut else '--check'), \
                    tempfile.TemporaryDirectory() as directory:
                host, aside = prepared(directory, False)
                self.assertEqual(host.run('--rollback', aside, FAULT=f'{renamed_at[False]} kill', tidy=False).returncode,
                                 -signal.SIGKILL)
                if power_cut:
                    power_cut_on(host)
                    self.assertEqual(host.run().returncode, 1)
                else:
                    self.assertEqual(host.run('--check').returncode, 0)
                self.assertTrue((host.home / 'docker-tun-backup' / f'{aside}.retired').exists())
                again = host.run('--rollback', aside)
                self.assertEqual(again.returncode, 0, again.stderr)
                self.assertIn(f'补完了上次没有完成的换回：dev 现在是 {aside}', again.stdout)
                self.assertNotIn('早已完成', again.stdout)
        # A swap that sets the container aside again is a run that went on: the record has served. Back once more,
        # the rollback cut off then, run again, was done long since.
        with tempfile.TemporaryDirectory() as directory:
            host, aside = prepared(directory, False)
            self.assertEqual(host.run('--rollback', aside, FAULT=f'{renamed_at[False] + 1} kill', tidy=False).returncode,
                             -signal.SIGKILL)
            backups = host.home / 'docker-tun-backup'
            former, = [name for name in host.boxes() if name != 'dev']
            self.assertEqual(host.run('--rollback', former).returncode, 0)
            self.assertEqual((backups / f'{aside}.returned').exists(), True)
            self.assertFalse((backups / f'{aside}.retired').exists())
            old_again = sorted(name for name in host.boxes() if name != 'dev')[-1]
            self.assertEqual(host.run('--rollback', old_again).returncode, 0)
            self.assertEqual(host.box('dev')['Id'], host.old_id)
            again = host.run('--rollback', aside)
            self.assertEqual(again.returncode, 0, again.stderr)
            self.assertIn(f'换回 {aside} 早已完成：dev 就是它', again.stdout)
            self.assertNotIn('补完', again.stdout)

        # The finish is not cut off: a signal on the way is acted on only at its end, a success.
        with tempfile.TemporaryDirectory() as directory:
            host, aside = prepared(directory, False)
            self.assertEqual(host.run('--rollback', aside, FAULT=f'{renamed_at[False]} kill', tidy=False).returncode,
                             -signal.SIGKILL)
            self.assertEqual(host.box('dev')['Id'], host.old_id)
            with tempfile.TemporaryDirectory() as other:
                copy = Rehearsal(other)
                copy.take(host)
                copy.forget_calls()
                self.assertEqual(copy.run('--rollback', aside).returncode, 0)
                update = copy.calls().index(['update', '--restart=always', host.old_id])
            host.forget_calls()
            result = host.run('--rollback', aside, FAULT=f'{update} signal', session=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('补完了上次没有完成的换回', result.stdout)
            self.assertEqual(host.tags()[f'{REPO}:checked'], OLD_IMAGE)
        # A policy of the user's own, given at the handover before the cut, is kept.
        with tempfile.TemporaryDirectory() as directory:
            host, aside = prepared(directory, False, 'unless-stopped')
            self.assertEqual(host.run('--rollback', aside, FAULT=f'{renamed_at[False] + 1} kill', tidy=False).returncode,
                             -signal.SIGKILL)
            dev = host.box('dev')
            self.assertEqual((dev['Id'], dev['HostConfig']['RestartPolicy']['Name']), (host.old_id, 'unless-stopped'))
            self.assertNotEqual(host.tags()[f'{REPO}:checked'], OLD_IMAGE)
            again = host.run('--rollback', aside)
            self.assertEqual(again.returncode, 0, again.stderr)
            self.assertIn('补完了上次没有完成的换回', again.stdout)
            self.assertIn('重启策略 unless-stopped', again.stdout)
            self.assertEqual(host.box('dev')['HostConfig']['RestartPolicy']['Name'], 'unless-stopped')

    def test_a_rollback_run_again_once_done_says_so_and_what_it_did_now(self):
        # Not cut off: run again, it says the rollback was done, and where the container it set aside is. Stopped by
        # hand since, its policy or :checked changed: done again, and said so; never as a rollback left unfinished.
        old_name, _, new = self.assert_rebuilt(self.host.run())
        self.host.edit('dev', '/etc/added-in-new.conf', 'new\n')
        first = self.host.run('--rollback', old_name)
        self.assertEqual(first.returncode, 0, first.stderr)
        aside, = [name for name in self.host.boxes() if name != 'dev']
        backups = self.host.home / 'docker-tun-backup'
        said = said_at_the_end(first, aside)
        self.assertRegex(said, said_listed(backups / (aside + '.changed')))
        done = (f'换回 {old_name} 早已完成：dev 就是它（容器 {self.host.old_id[:12]}），通过 docker-tun-status，重启策略 always；'
                f'{REPO}:checked 指向它的镜像。')
        result = self.host.run('--rollback', old_name)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(done + '\n', result.stdout)
        self.assertEqual(said_at_the_end(result, aside), said)
        self.assertNotIn('补完', result.stdout)
        self.host.docker('stop', 'dev')
        self.host.docker('update', '--restart=no', 'dev')
        self.host.docker('tag', new['Image'], f'{REPO}:checked')
        result = self.host.run('--rollback', old_name)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(done + '这次把重启策略设为 always、启动了它、把 :checked 改指它的镜像。\n', result.stdout)
        self.assertNotIn('补完', result.stdout)
        dev = self.host.box('dev')
        self.assertEqual((dev['Id'], dev['State']['Running'], dev['HostConfig']['RestartPolicy']['Name']),
                         (self.host.old_id, True, 'always'))
        self.assertEqual(self.host.tags()[f'{REPO}:checked'], OLD_IMAGE)

    def test_a_rollback_cut_off_between_the_renames_names_the_way_on_and_the_way_back(self):
        # kill -9 after the current container stepped aside and before the kept one took the name: nothing has the name,
        # the kept one runs under its own, maybe serving. A rebuild says how to use it and how to go back, naming the
        # container set aside by its record; with a power cut after, it names that one to bring back.
        def prepared(directory):
            host = Rehearsal(directory)
            self.assertEqual(host.run().returncode, 0)
            aside, = [name for name in host.boxes() if name != 'dev']
            host.edit('dev', '/etc/added-in-new.conf', 'new\n')
            host.forget_calls()
            return host, aside

        with tempfile.TemporaryDirectory() as directory:
            counting, aside = prepared(directory)
            self.assertEqual(counting.run('--rollback', aside).returncode, 0)
            cut = next(index for index, call in enumerate(counting.calls()) if call[0] == 'rename')
        for power_cut in (False, True):
            with self.subTest(power_cut=power_cut), tempfile.TemporaryDirectory() as directory:
                host, aside = prepared(directory)
                new_id = host.box('dev')['Id']
                backups = host.home / 'docker-tun-backup'
                self.assertEqual(host.run('--rollback', aside, FAULT=f'{cut} kill', tidy=False).returncode, -signal.SIGKILL)
                self.assertNotIn('dev', host.boxes())
                former, = [name for name in host.boxes() if name != aside]
                self.assertEqual(host.box(former)['Id'], new_id)
                if power_cut:
                    power_cut_on(host)
                result = host.run()
                self.assertEqual(result.returncode, 1)
                if power_cut:
                    self.assertIn(f'容器 dev 不存在。最近换下的是 {former}，要用它：', result.stderr)
                    self.assertTrue((backups / f'{former}.retired').exists())
                    with tempfile.TemporaryDirectory() as other:      # the newest kept container gone: the one before
                        copy = Rehearsal(other)
                        copy.take(host)
                        copy.docker('rm', former)
                        gone = copy.run()
                        self.assertIn(f'容器 dev 不存在。最近换下的是 {aside}，要用它：', gone.stderr)
                    back = re.search(r'要用它：(.*)（名字下没有容器，它直接接过名字）', result.stderr)[1]
                    done = host.shell(back)
                    self.assertEqual(done.returncode, 0, done.stderr)
                    self.assertEqual(host.box('dev')['Id'], new_id)
                    continue
                self.assertIn(f'容器 dev 不存在，以前重建留下的 {aside} 却在运行', result.stderr)
                self.assertIn(f'它自 ', result.stderr)
                use = re.search(r'要用它：(.*)（dev 不存在，它直接接过名字）', result.stderr)[1]
                back = re.search(r'要回到换回之前的 (\S+)：先 docker stop (\S+)，再 (.*)$', result.stderr, re.M)
                self.assertEqual((back[1], back[2]), (former, aside))
                with tempfile.TemporaryDirectory() as other:       # going back, in a copy
                    copy = Rehearsal(other)
                    copy.take(host)
                    copy.docker('stop', aside)
                    done = copy.shell(back[3])
                    self.assertEqual(done.returncode, 0, done.stderr)
                    dev = copy.box('dev')
                    self.assertEqual((dev['Id'], dev['State']['Running'], dev['HostConfig']['RestartPolicy']['Name']),
                                     (new_id, True, 'always'))
                    self.assertEqual(copy.tags()[f'{REPO}:checked'], dev['Image'])
                done = host.shell(use)                              # or on, naming what was set aside
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(host.box('dev')['Id'], host.old_id)
                self.assertIn(f'换下的容器停着保留：{former}。再换回去：', done.stdout)
                self.assertRegex(done.stdout, said_listed(backups / (former + '.changed')))
                self.assertEqual((backups / f'{former}.changed').read_text(), '/etc/added-in-new.conf\n')

    def test_going_back_and_forth_names_what_was_listed_before(self):
        # Each rollback lists only what changed since the last handover; what an earlier one listed for the
        # container now set aside is named, for the container brought back likely lacks it still.
        old_name, _, _ = self.assert_rebuilt(self.host.run())
        backups = self.host.home / 'docker-tun-backup'
        self.host.edit('dev', '/etc/added-in-new.conf', 'new\n')
        result = self.host.run('--rollback', old_name)
        self.assertIn('改过 1 个文件或目录', result.stdout)
        first, = [name for name in self.host.boxes() if name != 'dev']
        self.assertEqual((backups / f'{old_name}.returned').read_text().split()[0], self.host.old_id)
        result = self.host.run('--rollback', first)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('以前也换下过', result.stdout)
        second, = [name for name in self.host.boxes() if name != 'dev']
        with tempfile.TemporaryDirectory() as directory:
            copy = Rehearsal(directory)
            copy.take(self.host)
            self.host.forget_calls()
            result = self.host.run('--rollback', second)
            self.assertEqual(result.returncode, 0, result.stderr)
            # dev took the name from it at the rebuild: listed from then, which holds what the first rollback listed.
            rebuilt = ' '.join((backups / f'{old_name}.returned').read_text().splitlines()[0].split()[2:])
            self.assertIn(f'自 {rebuilt}（换下的容器当初从 dev 接过名字的时刻）起，换下的容器在家目录以外改过 1 个文件或目录',
                          result.stdout)
            third, = [name for name in self.host.boxes() if name != 'dev']
            self.assertEqual((backups / f'{third}.changed').read_text(), '/etc/added-in-new.conf\n')
            self.assertNotIn('以前也换下过', result.stdout)
            # The same rollback, cut off once the name changed hands and run again: no more named either.
            renamed = self.host.calls().index(['rename', self.host.old_id, 'dev'])
            copy.forget_calls()
            self.assertEqual(copy.run('--rollback', second, FAULT=f'{renamed} kill', tidy=False).returncode, -signal.SIGKILL)
            done = copy.run('--rollback', second)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn('补完了上次没有完成的换回', done.stdout)
            self.assertRegex(done.stdout, said_listed(copy.home / 'docker-tun-backup' / (third + '.changed')))
            self.assertNotIn('以前也换下过', done.stdout)
        # The same for what the old container changed after the snapshot, as the rebuild listed it.
        self.setUp()
        old_name, _, _ = self.assert_rebuilt(self.host.run(CHANGE_AFTER_COMMIT='/etc/post-snapshot.conf'))
        backups = self.host.home / 'docker-tun-backup'
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as other:
            copy = Rehearsal(directory)
            copy.take(self.host)
            self.host.forget_calls()
            self.assertEqual(self.host.run('--rollback', old_name).returncode, 0)
            aside, = [name for name in self.host.boxes() if name != 'dev']
            cut = Rehearsal(other)
            cut.take(self.host)
            self.host.forget_calls()
            result = self.host.run('--rollback', aside)
            # Cut off once the name changed hands and run again: the finish names it as well.
            renamed = self.host.calls().index(['rename', self.host.box('dev')['Id'], 'dev'])
            self.assertEqual(cut.run('--rollback', aside, FAULT=f'{renamed} kill', tidy=False).returncode, -signal.SIGKILL)
            done = cut.run('--rollback', aside)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn(f'换下的容器以前也换下过，那时列出的改动 dev 里多半也没有：'
                          f'{cut.home / "docker-tun-backup" / (old_name + ".changed")}', done.stdout)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(f'换下的容器以前也换下过，那时列出的改动 dev 里多半也没有：{backups / (old_name + ".changed")}',
                          result.stdout)
            # The same where the first rollback was cut off before its tag and never run again: its record is set
            # aside as used by the next run.
            with tempfile.TemporaryDirectory() as counted:
                counting = Rehearsal(counted)
                counting.take(copy)
                self.assertEqual(counting.run('--rollback', old_name).returncode, 0)
                calls = counting.calls()
            tag = next(index for index, call in enumerate(calls) if call[0] == 'tag')
            copy.forget_calls()
            self.assertEqual(copy.run('--rollback', old_name, FAULT=f'{tag} kill', tidy=False).returncode, -signal.SIGKILL)
            self.assertTrue((copy.home / 'docker-tun-backup' / f'{old_name}.retired').exists())
            aside, = [name for name in copy.boxes() if name != 'dev']
            result = copy.run('--rollback', aside)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(f'换下的容器以前也换下过，那时列出的改动 dev 里多半也没有：'
                          f'{copy.home / "docker-tun-backup" / (old_name + ".changed")}', result.stdout)
            self.assertFalse((copy.home / 'docker-tun-backup' / f'{old_name}.retired').exists())
            self.assertTrue((copy.home / 'docker-tun-backup' / f'{old_name}.returned').exists())
        # Back once more: the container set aside now listed nothing when it stood aside; the old one's listing is
        # not its to name.
        again, = [name for name in self.host.boxes() if name != 'dev']
        result = self.host.run('--rollback', again)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('以前也换下过', result.stdout)

    def test_a_listing_starts_where_the_current_container_first_took_the_name_from_the_one_brought_back(self):
        # What dev changed since it first took the name from the container brought back, that one lacks: listed from
        # then, though a rollback in between could not list it (dev was stopped then).
        old_name, _, _ = self.assert_rebuilt(self.host.run())
        backups = self.host.home / 'docker-tun-backup'
        self.host.edit('dev', '/etc/made-in-new.conf', 'new\n')
        self.host.docker('stop', 'dev')
        result = self.host.run('--rollback', old_name)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('换下的容器之前没有运行，没有列出它改过的文件', result.stdout)
        new_name, = [name for name in self.host.boxes() if name != 'dev']
        self.assertEqual(self.host.run('--rollback', new_name).returncode, 0)
        old_again, = [name for name in self.host.boxes() if name != 'dev']
        result = self.host.run('--rollback', old_again)
        self.assertEqual(result.returncode, 0, result.stderr)
        rebuilt = ' '.join((backups / f'{old_name}.returned').read_text().splitlines()[0].split()[2:])
        self.assertIn(f'列出现在的 dev 自 {rebuilt}（现在的 dev 当初从 {old_again} 接过名字的时刻）起在家目录以外改过的文件',
                      result.stdout)
        aside, = [name for name in self.host.boxes() if name != 'dev']
        self.assertEqual((backups / f'{aside}.changed').read_text(), '/etc/made-in-new.conf\n')
        self.assertNotIn('那次没有列全', result.stdout)      # this listing holds what that one would have
        # Across a rebuild in between: rebuilt twice, back to the first, then the second, then the first again.
        self.setUp()
        first, _, _ = self.assert_rebuilt(self.host.run())
        backups = self.host.home / 'docker-tun-backup'
        self.host.edit('dev', '/etc/made-in-b.conf', 'b\n')
        self.assertEqual(self.host.run().returncode, 0)
        second, = [name for name in self.host.boxes() if name not in ('dev', first)]
        result = self.host.run('--rollback', first)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('之后又重建过', result.stdout)
        self.assertEqual(self.host.run('--rollback', second).returncode, 0)
        first_again, = [name for name in self.host.boxes() if name not in ('dev', first, second)
                        and self.host.box(name)['Id'] == self.host.old_id]
        result = self.host.run('--rollback', first_again)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f'（换下的容器当初从 dev 接过名字的时刻）起，换下的容器在家目录以外改过 1 个文件或目录', result.stdout)
        aside = sorted(name for name in self.host.boxes() if name != 'dev')[-1]
        self.assertEqual((backups / f'{aside}.changed').read_text(), '/etc/made-in-b.conf\n')

    def test_an_earlier_listing_is_named_only_where_it_was_of_the_one_brought_back(self):
        # The old container's changes after the snapshot were listed when the first new one took over. A second new
        # one made from the old one since has them: going back to it names no listing of them.
        old_name, _, _ = self.assert_rebuilt(self.host.run(CHANGE_AFTER_COMMIT='/etc/post1.conf'))
        self.assertEqual(self.host.run('--rollback', old_name).returncode, 0)
        self.assertEqual(self.host.run().returncode, 0)                 # the old one rebuilt: post1 in the new one
        rebuilt = sorted(name for name in self.host.boxes() if name != 'dev')[-1]
        self.assertEqual(self.host.box(rebuilt)['Id'], self.host.old_id)
        result = self.host.run('--rollback', rebuilt)                   # the old one back, the second new one aside
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('列出现在的 dev 自', result.stdout)               # listed: no other handover widens it
        self.assertNotIn('又重建过', result.stdout)
        second_new = sorted(name for name in self.host.boxes() if name != 'dev')[-1]
        result = self.host.run('--rollback', second_new)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('以前也换下过', result.stdout)
        # Another container gave way to the one brought back before: what was listed then is not of the one set aside.
        self.setUp()
        old_name, _, _ = self.assert_rebuilt(self.host.run(CHANGE_AFTER_COMMIT='/etc/post1.conf'))
        self.assertEqual(self.host.run('--rollback', old_name).returncode, 0)
        first_new, = [name for name in self.host.boxes() if name != 'dev']
        self.assertEqual(self.host.run().returncode, 0)                 # the old one rebuilt: a third container
        result = self.host.run('--rollback', first_new)                 # the third one gives way to the first new one
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.host.home / 'docker-tun-backup' / f'{old_name}.returned').exists())
        self.assertNotIn('以前也换下过', result.stdout)

    def test_a_rebuild_cut_off_between_the_renames_names_the_old_container_by_its_record(self):
        # kill -9 after the old container stepped aside and before the new one took the name: nothing has the name.
        # The next run names the old container to go back to as the record of the swap has it, the new one running
        # or, after a power cut, stopped.
        with tempfile.TemporaryDirectory() as directory:
            counting = Rehearsal(directory)
            self.assertEqual(counting.run().returncode, 0)
            aside = counting.calls().index(['rename', counting.old_id, 'dev-20261207T000001Z'])
        for power_cut in (False, True):
            with self.subTest(power_cut=power_cut), tempfile.TemporaryDirectory() as directory:
                host = Rehearsal(directory)
                self.assertEqual(host.run(FAULT=f'{aside} kill', tidy=False).returncode, -signal.SIGKILL)
                self.assertEqual(sorted(host.boxes()), ['dev-20261207T000001Z', 'dev-new'])
                if power_cut:
                    power_cut_on(host)
                result = host.run()
                self.assertEqual(result.returncode, 1)
                if power_cut:
                    self.assertIn('上次重建留下的 dev-new 停着，但运行过', result.stderr)
                    back = re.search(r'dev 不存在，用原来的容器就执行 (.*)$', result.stderr, re.M)[1]
                else:
                    self.assertIn('上次重建被打断，留下的 dev-new 在运行，占着端口，dev 不存在', result.stderr)
                    back = re.search(r'不要它：(docker rm -f dev-new && .*)$', result.stderr, re.M)[1]
                    self.assertTrue(back.startswith('docker rm -f dev-new && '), back)
                    back = back[len('docker rm -f dev-new && '):]
                    host.docker('rm', '-f', 'dev-new')
                self.assertEqual(back, 'docker rename dev-20261207T000001Z dev && docker update --restart=always dev && '
                                       'docker start dev')
                done = host.shell(back)
                self.assertEqual(done.returncode, 0, done.stderr)
                dev = host.box('dev')
                self.assertEqual((dev['Id'], dev['State']['Running'], dev['HostConfig']['RestartPolicy']['Name']),
                                 (host.old_id, True, 'always'))

    def test_a_rollback_run_again_says_why_that_one_listed_nothing(self):
        # A rollback from dev stopped by hand, or from a container rebuilt since, lists nothing and says why at its end.
        # Cut off once the names began to change hands, the same rollback run again says what that one would have.
        for remade in (False, True):
            with self.subTest(remade=remade):
                self.setUp()
                old_name, _, _ = self.assert_rebuilt(self.host.run())
                self.host.edit('dev', '/etc/added-in-new.conf', 'new\n')
                if remade:
                    self.assertEqual(self.host.run().returncode, 0)
                    self.host.edit('dev', '/etc/added-in-second.conf', 'second\n')
                    why = '之后又重建过（换下的容器的镜像建于 '
                else:
                    self.host.docker('stop', 'dev')
                    why = '换下的容器之前没有运行，没有列出它改过的文件；'
                with tempfile.TemporaryDirectory() as directory:
                    whole = Rehearsal(directory)
                    whole.take(self.host)
                    whole.forget_calls()
                    result = whole.run('--rollback', old_name)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    aside = sorted(name for name in whole.boxes() if name != 'dev')[-1]
                    said = said_at_the_end(result, aside).replace(str(whole.home), '~')
                    self.assertIn(why, said)
                    calls = whole.calls()
                renames = [index for index, call in enumerate(calls) if call[0] == 'rename']
                tagged = [index for index, call in enumerate(calls) if call[0] == 'tag'][-1]
                for index in (renames[0], renames[1], renames[1] + 1, tagged):
                    with self.subTest(call=index, what=' '.join(calls[index][:2])), \
                            tempfile.TemporaryDirectory() as directory:
                        host = Rehearsal(directory)
                        host.take(self.host)
                        host.forget_calls()
                        cut = host.run('--rollback', old_name, FAULT=f'{index} kill', tidy=False)
                        self.assertEqual(cut.returncode, -signal.SIGKILL)
                        self.assertNotIn(why, cut.stdout)
                        again = host.run('--rollback', old_name)
                        self.assertEqual(again.returncode, 0, again.stderr)
                        self.assertEqual(host.box('dev')['Id'], host.old_id)
                        self.assertEqual(said_at_the_end(again, aside).replace(str(host.home), '~'), said)

    def test_what_a_kept_container_changed_is_listed_from_when_it_stood_aside_itself(self):
        # The old container ran after it stood aside; then a second rebuild, and a rollback to the old one. What the old
        # one changed since it stood aside, the second new one lacks: its record says so apart, and a rollback from the
        # old one to it lists from then; one from another container does not. What the second new one changed itself,
        # it changed once it stood aside: its own time, listed from, and not passed on.
        old_name, _, _ = self.assert_rebuilt(self.host.run())
        backups = self.host.home / 'docker-tun-backup'
        self.host.docker('stop', 'dev')
        self.host.docker('start', old_name)
        self.host.edit(old_name, '/etc/in-old-while-kept.conf', 'old\n')
        self.host.docker('stop', old_name)
        self.host.docker('start', 'dev')
        self.host.edit('dev', '/etc/in-first-new.conf', 'first\n')
        self.assertEqual(self.host.run().returncode, 0)
        first_new = sorted(name for name in self.host.boxes() if name not in ('dev', old_name))[-1]
        self.host.edit('dev', '/etc/in-second-before.conf', 'second\n')
        self.assertEqual(self.host.run('--rollback', old_name).returncode, 0)
        second = sorted(name for name in self.host.boxes() if name != 'dev')[-1]     # set aside just now
        record = (backups / f'{second}.retired').read_text().splitlines()
        aside = (backups / f'{old_name}.returned').read_text().splitlines()[0].split(maxsplit=1)[1]
        own = record[0].split(maxsplit=1)[1]
        self.assertEqual(record[1:3], [self.host.old_id, aside])  # the old one took the name; when it stood aside
        self.assertLess(int(aside.split()[0]), int(own.split()[0]))
        aside_text, own_text = aside.split(maxsplit=1)[1], own.split(maxsplit=1)[1]
        with tempfile.TemporaryDirectory() as directory:
            copy = Rehearsal(directory)
            copy.take(self.host)
            result = copy.run('--rollback', second)                # from the old one: listed from when it stood aside
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(f'列出现在的 dev 自 {aside_text}（现在的 dev 先前退下的时刻，它退下之后运行过）起', result.stdout)
            self.assertIn(f'自 {aside_text}（换下的容器先前退下的时刻，它退下之后运行过）起，换下的容器在家目录以外改过 1 个文件或目录',
                          result.stdout)
            set_aside = sorted(name for name in copy.boxes() if name != 'dev')[-1]
            self.assertEqual((copy.home / 'docker-tun-backup' / f'{set_aside}.changed').read_text(),
                             '/etc/in-old-while-kept.conf\n')
        with tempfile.TemporaryDirectory() as directory:
            copy = Rehearsal(directory)
            copy.take(self.host)
            result = copy.run('--rollback', first_new)             # to the one it gave way to: from then
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(f'列出现在的 dev 自 {aside_text}（{first_new} 当初从现在的 dev 接过名字的时刻）起', result.stdout)
            self.assertIn(f'自 {aside_text}（dev 当初从换下的容器接过名字的时刻）起，换下的容器在家目录以外改过 1 个文件或目录',
                          result.stdout)
            set_aside = sorted(name for name in copy.boxes() if name != 'dev')[-1]
            self.assertEqual((copy.home / 'docker-tun-backup' / f'{set_aside}.changed').read_text(),
                             '/etc/in-old-while-kept.conf\n')
            result = copy.run('--rollback', second)                # from another: not from when the old one stood aside
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn(aside_text, result.stdout)
            self.assertNotIn('/etc/in-first-new.conf', result.stdout)
            set_aside = sorted(name for name in copy.boxes() if name != 'dev')[-1]
            self.assertFalse((copy.home / 'docker-tun-backup' / f'{set_aside}.changed').exists())
        with tempfile.TemporaryDirectory() as directory:
            counting = Rehearsal(directory)
            counting.take(self.host)
            counting.forget_calls()
            self.assertEqual(counting.run('--rollback', second).returncode, 0)
            start = [call[0] for call in counting.calls()].index('start')
        self.host.forget_calls()
        self.assertEqual(self.host.run('--rollback', second, FAULT=f'{start} kill', tidy=False).returncode, -signal.SIGKILL)
        self.host.edit(second, '/etc/in-second-after-cut.conf', 'cut\n')
        result = self.host.run()
        self.assertEqual(result.returncode, 1)
        self.assertIn(f'它自 {own_text} 起在家目录以外改过 1 个文件或目录，dev 里没有', result.stderr)
        self.assertEqual((backups / f'{second}.ran.changed').read_text(), '/etc/in-second-after-cut.conf\n')
        result = self.host.run('--rollback', second)
        self.assertEqual(result.returncode, 0, result.stderr)
        old_again, = [name for name in self.host.boxes() if self.host.box(name)['Id'] == self.host.old_id]
        self.assertEqual((backups / f'{old_again}.retired').read_text().splitlines()[1:3], [self.host.box('dev')['Id'], own])
        self.host.edit('dev', '/etc/in-second-later.conf', 'later\n')
        result = self.host.run('--rollback', old_again)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f'列出现在的 dev 自 {own_text}（{old_again} 当初从现在的 dev 接过名字的时刻）起在家目录以外改过的文件',
                      result.stdout)
        self.assertNotIn('又重建过', result.stdout)
        set_aside = sorted(name for name in self.host.boxes() if name != 'dev')[-1]
        self.assertEqual((backups / f'{set_aside}.changed').read_text(),
                         '/etc/in-second-after-cut.conf\n/etc/in-second-later.conf\n')

    def test_what_a_kept_container_changed_while_it_ran_is_listed_however_often_the_two_swap(self):
        # The old container ran after it stood aside and changed a file; a second rebuild; then back and forth between
        # the old one and the second new one, which never had that file. Each way from the old one to the second new
        # one lists from when the old one stood aside, as the first record of the two says, however many came since.
        old_name, _, _ = self.assert_rebuilt(self.host.run())
        backups = self.host.home / 'docker-tun-backup'
        self.host.docker('stop', 'dev')
        self.host.docker('start', old_name)
        self.host.edit(old_name, '/etc/in-old-while-kept.conf', 'old\n')
        self.host.docker('stop', old_name)
        self.host.docker('start', 'dev')
        self.assertEqual(self.host.run().returncode, 0)
        stood = (backups / f'{old_name}.retired').read_text().splitlines()[0].split(maxsplit=2)[2]
        second_id = self.host.box('dev')['Id']
        target = old_name
        for step in range(4):
            result = self.host.run('--rollback', target)
            self.assertEqual(result.returncode, 0, result.stderr)
            target = sorted(name for name in self.host.boxes() if name != 'dev')[-1]
            if step % 2:
                self.assertEqual(self.host.box('dev')['Id'], second_id)
                self.assertIn(f'自 {stood}（换下的容器先前退下的时刻，它退下之后运行过）起，换下的容器在家目录以外改过 1 个文件或目录',
                              result.stdout)
                self.assertEqual((backups / f'{target}.changed').read_text(), '/etc/in-old-while-kept.conf\n')
                self.assertNotIn('以前也换下过', result.stdout)     # what was listed the way before is in this one

    def test_an_earlier_listing_is_named_where_it_reaches_back_before_this_one(self):
        # Back and forth: the second way from the new container to the old one lists from the rebuild, as the first
        # did; that one's listing is in this one, and not named. Where it reached back further, it is.
        old_name, _, _ = self.assert_rebuilt(self.host.run())
        backups = self.host.home / 'docker-tun-backup'
        self.host.edit('dev', '/etc/added-in-new.conf', 'new\n')
        self.assertEqual(self.host.run('--rollback', old_name).returncode, 0)
        first, = [name for name in self.host.boxes() if name != 'dev']
        record = (backups / f'{first}.retired').read_text().splitlines()
        start = int(record[3].split()[0])
        self.assertEqual(record[3], f'{start} listed')
        self.assertEqual(self.host.run('--rollback', first).returncode, 0)
        second, = [name for name in self.host.boxes() if name != 'dev']
        for line, named in ((f'{start} listed', False), (f'{start - 1} listed', True), (f'{start} unlisted', False),
                            ('- unlisted', True), ('', True)):
            with self.subTest(line=line), tempfile.TemporaryDirectory() as directory:
                copy = Rehearsal(directory)
                copy.take(self.host)
                path = copy.home / 'docker-tun-backup' / f'{first}.returned'
                path.write_text('\n'.join(record[:3] + [line] + record[4:]) + '\n')
                result = copy.run('--rollback', second)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f'列出现在的 dev 自 ', result.stdout)
                note = f'换下的容器以前也换下过，那时列出的改动 dev 里多半也没有：{path.with_suffix(".changed")}'
                if named:       # not said whole where it was not listed whole then
                    self.assertIn(note + ('\n' if line.endswith(' listed') else '（那次的清单可能不全）\n'), result.stdout)
                else:
                    self.assertNotIn(note, result.stdout)
                self.assertNotIn('那次没有列全', result.stdout)
        # Nothing listed then, and not within this listing: the end says so.
        with tempfile.TemporaryDirectory() as directory:
            copy = Rehearsal(directory)
            copy.take(self.host)
            listing = copy.home / 'docker-tun-backup' / f'{first}.changed'
            listing.unlink()
            path = listing.with_suffix('.returned')
            for line, said in ((f'{start - 1} unlisted', True), (f'{start - 1} listed', False), (f'{start} unlisted', False)):
                with self.subTest(line=line, changed=False), tempfile.TemporaryDirectory() as other:
                    again = Rehearsal(other)
                    again.take(copy)
                    again_path = again.home / 'docker-tun-backup' / path.name
                    again_path.write_text('\n'.join(record[:3] + [line] + record[4:]) + '\n')
                    result = again.run('--rollback', second)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    gave = ' '.join(record[0].split()[2:])
                    log = again.home / 'docker-tun-backup' / f'dev-rebuild-{first[len("dev-"):]}.log'
                    self.assertTrue(log.exists())       # what that run printed, a listing it could not keep too
                    self.assertEqual(f'换下的容器以前（{gave}）也换下过，那次没有列全或没能存下它改过的文件（那次运行的输出在 '
                                     f'{log}），那之前它的一些改动 dev 里多半也没有。\n' in result.stdout, said, result.stdout)
                    self.assertNotIn('那时列出的改动', result.stdout)

    def test_a_way_back_that_listed_nothing_is_said_when_the_two_swap_again(self):
        # Rebuilt twice; the second new one changes a file, then is stopped by hand, or runs on (made after the old one
        # stood aside, it cannot be listed either). Back to the old one: nothing listed. To the second new one and back
        # once more: listed from when it first gave way, and the end says that the first way listed nothing then.
        for stopped in (True, False):
            with self.subTest(stopped=stopped):
                self.setUp()
                first, _, _ = self.assert_rebuilt(self.host.run())
                self.assertEqual(self.host.run().returncode, 0)
                self.host.edit('dev', '/etc/in-second.conf', 'second\n')
                if stopped:
                    self.host.docker('stop', 'dev')
                result = self.host.run('--rollback', first)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('之前没有运行' if stopped else '之后又重建过', result.stdout)
                self.assertNotIn('那次没有列全', result.stdout)
                second = sorted(name for name in self.host.boxes() if name != 'dev')[-1]
                record = (self.host.home / 'docker-tun-backup' / f'{second}.retired').read_text().splitlines()
                gave = ' '.join(record[0].split()[2:])
                self.assertRegex(record[3], r'^\d+ unlisted$')
                self.assertEqual(self.host.run('--rollback', second).returncode, 0)
                again = sorted(name for name in self.host.boxes() if name != 'dev')[-1]
                result = self.host.run('--rollback', again)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f'自 {gave}（dev 当初从换下的容器接过名字的时刻）起，换下的容器在家目录以外没有改过文件', result.stdout)
                log = self.host.home / 'docker-tun-backup' / f'dev-rebuild-{second[len("dev-"):]}.log'
                self.assertIn(f'换下的容器以前（{gave}）也换下过，那次没有列全或没能存下它改过的文件（那次运行的输出在 {log}），'
                              '那之前它的一些改动 dev 里多半也没有。\n', result.stdout)
                self.assertIn('之前没有运行' if stopped else '之后又重建过', log.read_text())     # why, as said then

    def test_a_rollback_run_again_later_says_what_it_said_in_names_that_still_hold(self):
        # Back and forth three times, then the first rollback run again: done long since. It names the container set
        # aside last and repeats what that rollback said, where the container brought back is dev, as it is now: not a
        # name it had then and has no more.
        old_name, _, _ = self.assert_rebuilt(self.host.run())
        target = old_name
        for step in range(3):
            self.host.edit('dev', f'/etc/step{step}.conf', 'step\n')
            result = self.host.run('--rollback', target)
            self.assertEqual(result.returncode, 0, result.stderr)
            target = sorted(name for name in self.host.boxes() if name != 'dev')[-1]
        said = said_at_the_end(result, target)
        self.assertRegex(said, said_listed(self.host.home / 'docker-tun-backup' / (target + '.changed')))
        result = self.host.run('--rollback', old_name)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f'换回 {old_name} 早已完成：dev 就是它', result.stdout)
        self.assertEqual(said_at_the_end(result, target), said)
        boxes = self.host.boxes()
        for kept in re.findall(r'dev-\d{8}T\d{6}Z(?![.\d])', said):
            self.assertIn(kept, boxes, said)

    def test_a_record_that_cannot_be_written_is_said(self):
        # The disk that holds the backups is full when the record is written: its file is made, the write fails. The
        # run says so, as where the file cannot be made.
        tools = self.host.root / 'tools'
        (tools / 'docker').rename(tools / 'docker.real')
        (tools / 'docker').write_text('#!/bin/bash\n'
                                      'if [[ $1 == commit ]]; then mkdir -p "$HOME/docker-tun-backup"; '
                                      'ln -s /dev/full "$HOME/docker-tun-backup/dev-20261207T000001Z.retiring"; fi\n'
                                      'exec "$(dirname "$0")/docker.real" "$@"\n')
        (tools / 'docker').chmod(0o755)
        result = self.host.run()
        old_name, _, _ = self.assert_rebuilt(result)
        self.assertEqual(old_name, 'dev-20261207T000001Z')
        self.assertIn(f'注意：没能记下旧容器退下的时刻（{self.host.home / "docker-tun-backup" / old_name}.retired）', result.stderr)
        self.assertTrue((self.host.home / 'docker-tun-backup' / f'{old_name}.retiring').is_symlink())

    def test_a_rollback_set_aside_by_another_finished_later_was_done_long_since(self):
        # A rollback cut off after the kept container took the name; then, instead of that one run again, a rollback
        # to the container it set aside, itself cut off (after that one took the name, or between the renames) and
        # finished by running it again. The container the first brought back has stood aside again: the record of the
        # first has served, and its command run again later says that it was done long since.
        def index_of(host, args, call):
            with tempfile.TemporaryDirectory() as other:
                counting = Rehearsal(other)
                counting.take(host)
                counting.forget_calls()
                self.assertEqual(counting.run(*args).returncode, 0)
                return next(number for number, made in enumerate(counting.calls()) if made[:len(call)] == call)

        for cut in ('after the name', 'between the renames'):
            with self.subTest(cut=cut):
                self.setUp()
                host = self.host
                backups = host.home / 'docker-tun-backup'
                first, _, _ = self.assert_rebuilt(host.run())
                old_id, new_id = host.box(first)['Id'], host.box('dev')['Id']
                at = index_of(host, ('--rollback', first), ['rename', old_id, 'dev'])
                host.forget_calls()
                self.assertEqual(host.run('--rollback', first, FAULT=f'{at} kill', tidy=False).returncode,
                                 -signal.SIGKILL)
                new_aside, = [name for name in host.boxes() if name != 'dev']
                self.assertEqual(host.box(new_aside)['Id'], new_id)
                self.assertTrue((backups / f'{first}.retired').exists())
                at = index_of(host, ('--rollback', new_aside),
                              ['rename', new_id, 'dev'] if cut == 'after the name' else ['rename', old_id])
                host.forget_calls()
                self.assertEqual(host.run('--rollback', new_aside, FAULT=f'{at} kill', tidy=False).returncode,
                                 -signal.SIGKILL)
                self.assertEqual('dev' in host.boxes(), cut == 'after the name')
                result = host.run('--rollback', new_aside)
                self.assertEqual(result.returncode, 0, result.stderr)
                old_aside, = [name for name in host.boxes() if name != 'dev']
                self.assertEqual((host.box('dev')['Id'], host.box(old_aside)['Id']), (new_id, old_id))
                self.assertIn(f'换下的容器停着保留：{old_aside}。', result.stdout)
                self.assertFalse((backups / f'{first}.retired').exists())
                self.assertTrue((backups / f'{first}.returned').exists())
                self.assertTrue((backups / f'{old_aside}.retired').exists())
                self.assertEqual(host.run('--rollback', old_aside).returncode, 0)
                self.assertEqual(host.box('dev')['Id'], old_id)
                result = host.run('--rollback', first)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f'换回 {first} 早已完成：dev 就是它', result.stdout)
                self.assertNotIn('补完', result.stdout)

    def test_keeping_the_new_container_of_a_run_cut_off_names_the_old_one_as_its_record_does(self):
        # kill -9 once the old container gave up its policy, before it stepped aside: its record and its listing bear
        # the name it was to have. Keeping the new one as the next run says names the old one so; the record then
        # serves a rollback to it. Dropping the new one instead leaves the record naming nothing, and it goes.
        with tempfile.TemporaryDirectory() as directory:
            counting = Rehearsal(directory)
            self.assertEqual(counting.run().returncode, 0)
            settle = counting.calls().index(['update', '--restart=no', counting.old_id])
        result = self.host.run(FAULT=f'{settle} kill', CHANGE_AFTER_COMMIT='/etc/post-snapshot.conf', tidy=False)
        self.assertEqual(result.returncode, -signal.SIGKILL)
        backups = self.host.home / 'docker-tun-backup'
        record = backups / 'dev-20261207T000001Z.retiring'
        self.assertTrue(record.exists())
        result = self.host.run()
        self.assertEqual(result.returncode, 1)
        keep = re.search(r'保留它：(.*?)；不要它就执行：(.*)$', result.stderr, re.M)
        self.assertIn('docker rename dev dev-20261207T000001Z && ', keep[1])
        self.assertTrue(record.exists())                    # kept while the new container is there
        with tempfile.TemporaryDirectory() as directory:    # dropping the new one, in a copy
            copy = Rehearsal(directory)
            copy.take(self.host)
            done = copy.shell(keep[2].split('（')[0])
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(copy.run('--check').returncode, 0)
            self.assertEqual(list((copy.home / 'docker-tun-backup').glob('*.reti*')), [])
        done = self.host.shell(keep[1])
        self.assertEqual(done.returncode, 0, done.stderr)
        self.host.edit('dev', '/etc/added-in-new.conf', 'new\n')
        result = self.host.run('--rollback', 'dev-20261207T000001Z')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('（dev-20261207T000001Z 退下时记下的时刻）起', result.stdout)
        aside, = [name for name in self.host.boxes() if name != 'dev']
        self.assertEqual((backups / f'{aside}.changed').read_text(), '/etc/added-in-new.conf\n')
        # Going back to the new one names what the old one changed after the snapshot, as listed then.
        result = self.host.run('--rollback', aside)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f'换下的容器以前也换下过，那时列出的改动 dev 里多半也没有：{backups / "dev-20261207T000001Z.changed"}',
                      result.stdout)

    def test_a_kept_container_that_runs_goes_on_running_where_the_rollback_to_it_fails(self):
        # It already runs (a rollback cut off by kill -9 during its acceptance, or started by hand) and may serve: a
        # rollback to it that fails, or that a signal cuts off, leaves it running under its own name.
        old_name, _, _ = self.assert_rebuilt(self.host.run())
        self.host.docker('stop', 'dev')
        self.host.docker('start', old_name)
        self.host.change(old_name, lambda box: box['attrs'].update(status=1))
        self.host.forget_calls()
        result = self.host.run('--rollback', old_name)
        self.assertEqual(result.returncode, 1)
        self.assertIn('原来的 dev 已经回来，和换之前一样停着，重启策略 always。', result.stderr)
        self.assertIn(f'{old_name} 没有接过名字，和换之前一样在运行，仍叫 {old_name}，重启策略 no。', result.stderr)
        first = self.host.calls().index(['exec', self.host.old_id, 'docker-tun-status'])
        self.host.change(old_name, lambda box: box['attrs'].update(status=0))
        for fault in ('', f'{first} signal', f'{first} ctrl-c'):
            with self.subTest(fault=fault):
                if fault:
                    self.host.forget_calls()
                    result = self.host.run('--rollback', old_name, FAULT=fault, session=True)
                    self.assertGreater(result.returncode, 128)
                    self.assertIn('替换没有完成', result.stderr)
                boxes = self.host.boxes()
                self.assertTrue(boxes[old_name]['State']['Running'])
                self.assertEqual(boxes[old_name]['HostConfig']['RestartPolicy']['Name'], 'no')
                self.assertFalse(boxes['dev']['State']['Running'])
                self.assertEqual(boxes['dev']['HostConfig']['RestartPolicy']['Name'], 'always')
        # Where it stops during its trial, nothing serves: said, with both ways on.
        self.host.change(old_name, lambda box: box['attrs'].update(dies=1))
        result = self.host.run('--rollback', old_name)
        self.assertEqual(result.returncode, 1)
        self.assertIn('原来的 dev 已经回来，和换之前一样停着，重启策略 always。', result.stderr)
        self.assertIn(f'注意：{old_name} 换之前在运行，验收时停了下来，现在没有容器在服务。要它照旧运行：docker start '
                      f'{self.host.old_id[:12]}；要用原来的 dev：docker start dev', result.stderr)
        self.assertNotIn('没能完全换回', result.stderr)
        self.host.change(old_name, lambda box: box['attrs'].pop('dies'))
        self.host.docker('start', old_name)
        # Accepted, it takes the name as usual.
        result = self.host.run('--rollback', old_name)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.host.box('dev')['Id'], self.host.old_id)

    def test_a_kept_container_that_ran_more_than_once_since_it_stood_aside_is_listed_from_then(self):
        # Docker keeps the last start of a container only. One brought back that had run by hand, and then failed an
        # acceptance, holds what it changed by hand: the way back lists from when it stood aside.
        old_name, _, _ = self.assert_rebuilt(self.host.run())
        backups = self.host.home / 'docker-tun-backup'
        self.host.docker('stop', 'dev')
        self.host.docker('start', old_name)
        self.host.edit(old_name, '/etc/by-hand.conf', 'by hand\n')
        self.host.docker('stop', old_name)
        self.host.docker('start', 'dev')
        result = self.host.run('--check')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stderr, rf'注意：以前重建留下的 {old_name} 退下之后又运行过（最近一次在 2026-12-07 '
                                        r'\d\d:\d\d:\d\d UTC 启动：.*要用它：bash .*rebuild\.sh --name dev --rollback ' + old_name)
        self.host.change(old_name, lambda box: box['attrs'].update(status=1))
        self.assertEqual(self.host.run('--rollback', old_name).returncode, 1)       # started again, and put back
        self.host.change(old_name, lambda box: box['attrs'].update(status=0))
        result = self.host.run('--rollback', old_name)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('退下之后又运行过', result.stderr)        # not of the one it brings back
        aside, = [name for name in self.host.boxes() if name != 'dev']
        result = self.host.run('--rollback', aside)
        self.assertEqual(result.returncode, 0, result.stderr)
        newest = sorted(name for name in self.host.boxes() if name != 'dev')[-1]
        self.assertIn('/etc/by-hand.conf\n', (backups / f'{newest}.changed').read_text())

    def test_a_rollback_past_a_later_rebuild_lists_nothing(self):
        # The files of an image made after the kept container stopped were all unpacked later than its stop: a
        # listing by that time would hold every one of them.
        first, _, _ = self.assert_rebuilt(self.host.run())
        result = self.host.run()
        self.assertEqual(result.returncode, 0, result.stderr)
        stopped = self.host.box(first)['State']['FinishedAt']
        made = self.host.image(f'{REPO}:checked')['Created']
        self.host.forget_calls()
        result = self.host.run('--rollback', first)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f'{stopped[:10]} {stopped[11:19]} UTC（dev 先前退下时记下的时刻）之后又重建过（换下的容器的镜像建于 '
                      f'{made[:10]} {made[11:19]} UTC）', result.stdout)
        self.assertEqual([call for call in self.host.calls() if call[0] == 'exec' and call[4:5] and call[4].startswith('{ find')],
                         [])
        self.assertEqual(self.host.box('dev')['Id'], self.host.old_id)

    def test_a_rollback_whose_container_fails_puts_the_current_one_back(self):
        old_name, _, new = self.assert_rebuilt(self.host.run())
        self.host.change(old_name, lambda box: box['attrs'].update(status=1))
        for running in (True, False):
            with self.subTest(running=running):
                if not running:
                    self.host.docker('stop', 'dev')
                result = self.host.run('--rollback', old_name)
                self.assertEqual(result.returncode, 1)
                self.assertIn(f'{old_name}（{self.host.old_id[:12]}）没有通过 docker-tun-status', result.stderr)
                self.assertIn('在运行，docker-tun-status 通过' if running else '和换之前一样停着', result.stderr)
                boxes = self.host.boxes()
                self.assertEqual(sorted(boxes), ['dev', old_name])
                self.assertEqual(boxes['dev']['Id'], new['Id'])
                self.assertEqual(boxes['dev']['State']['Running'], running)
                self.assertEqual(boxes['dev']['HostConfig']['RestartPolicy']['Name'], 'always')
                self.assertFalse(boxes[old_name]['State']['Running'])
                self.assertEqual(boxes[old_name]['HostConfig']['RestartPolicy']['Name'], 'no')
                self.assertEqual(self.host.tags()[f'{REPO}:checked'], new['Image'])

    def test_rollback_with_nothing_under_the_name_gives_it_to_the_kept_container(self):
        old_name, _, new = self.assert_rebuilt(self.host.run())
        self.host.docker('rm', '-f', 'dev')
        result = self.host.run('--rollback', old_name)
        self.assertEqual(result.returncode, 0, result.stderr)
        dev, = self.host.boxes().values()
        self.assertEqual(dev['Id'], self.host.old_id)
        self.assertEqual(dev['Name'], '/dev')
        self.assertTrue(dev['State']['Running'])
        self.assertEqual(dev['HostConfig']['RestartPolicy']['Name'], 'always')
        self.assertEqual(self.host.tags()[f'{REPO}:checked'], OLD_IMAGE)
        self.assertIn('通过 docker-tun-status', result.stdout)
        # One that starts and does not pass: said so, left running.
        self.setUp()
        old_name, _, _ = self.assert_rebuilt(self.host.run())
        self.host.docker('rm', '-f', 'dev')
        self.host.change(old_name, lambda box: box['attrs'].update(status=1))
        result = self.host.run('--rollback', old_name)
        self.assertEqual(result.returncode, 1)
        self.assertIn(f'dev（原 {old_name}）在运行，但 docker-tun-status 没有通过：docker exec dev docker-tun-status', result.stderr)
        self.assertNotIn('通过 docker-tun-status', result.stdout)
        dev, = self.host.boxes().values()
        self.assertEqual(dev['Name'], '/dev')
        self.assertTrue(dev['State']['Running'])
        # One that stops again as it is checked: said so, with where to look and how to try again.
        self.setUp()
        old_name, _, _ = self.assert_rebuilt(self.host.run())
        self.host.docker('rm', '-f', 'dev')
        self.host.change(old_name, lambda box: box['attrs'].update(dies=1))
        result = self.host.run('--rollback', old_name)
        self.assertEqual(result.returncode, 1)
        again = re.search(rf'dev（原 {old_name}）启动后又停了下来，没有通过 docker-tun-status。原因见 docker logs --tail 50 dev。'
                          rf'刚启动时 docker-tun-status 可能要过一会儿才通过。再试：(.*)$', result.stderr, re.M)
        self.assertEqual(again[1], f'docker start dev && docker exec dev docker-tun-status && '
                                   f'docker tag {OLD_IMAGE[len("sha256:"):]} {REPO}:checked')
        dev, = self.host.boxes().values()
        self.assertEqual((dev['Name'], dev['State']['Running']), ('/dev', False))
        self.host.change('dev', lambda box: box['attrs'].pop('dies'))
        for attempt in range(3):                            # as it says: the check may pass only after a while
            done = self.host.shell(again[1])
            if done.returncode == 0:
                break
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.host.tags()[f'{REPO}:checked'], OLD_IMAGE)

    def test_a_lone_rollback_cut_off_anywhere_ends_done_or_says_what_is_left(self):
        # With nothing under the name the kept container takes it in three steps, not interrupted. A step that
        # fails, or that is done and still reported failed, leaves the commands that finish the job, read back from
        # Docker; before the first step nothing has changed and the rollback can be run again.
        def prepared(directory):
            host = Rehearsal(directory)
            result = host.run()
            self.assertEqual(result.returncode, 0, result.stderr)
            aside, = [name for name in host.boxes() if name != 'dev']
            host.docker('rm', '-f', 'dev')
            host.forget_calls()
            return host, aside

        with tempfile.TemporaryDirectory() as directory:
            host, aside = prepared(directory)
            self.assertEqual(host.run('--rollback', aside).returncode, 0)
            verbs = host.verbs()
        renamed = verbs.index('rename')

        def attempt(case):
            index, kind = case
            with tempfile.TemporaryDirectory() as directory:
                host, aside = prepared(directory)
                first = host.run('--rollback', aside, FAULT=f'{index} {kind}', session=True)
                fix = re.search(r'请执行：(.*)', first.stderr)
                then = None
                if fix:
                    then = host.shell(fix[1])
                elif first.returncode:
                    then = host.run('--rollback', aside)
                return case, first, fix and fix[1], then, host.boxes(), host.old_id, aside, host.tags()

        cases = [(index, kind) for index in range(len(verbs)) for kind in ('fail', 'late', 'signal', 'ctrl-c-during')]
        with ThreadPoolExecutor(8) as pool:
            outcomes = list(pool.map(attempt, cases))
        for (index, kind), first, fix, then, boxes, old_id, aside, tags in outcomes:
            with self.subTest(call=index, verb=verbs[index], kind=kind):
                report = first.stderr + (then.stderr if then else '')
                if kind in ('signal', 'ctrl-c-during') and index >= renamed:
                    self.assertEqual(first.returncode, 0, report)
                if index < renamed and first.returncode:
                    self.assertIsNone(fix, report)
                if kind == 'fail' and renamed <= index <= renamed + 2 or kind == 'late' and renamed <= index <= renamed + 1:
                    self.assertIsNotNone(fix, report)           # a step left undone: named, with what does it
                if fix:
                    self.assertRegex(first.stderr, f'没能把 {aside} 完全换成 dev（它现在名为 ', report)
                    self.assertRegex(fix, rf'docker exec dev docker-tun-status && docker tag {OLD_IMAGE[7:]} {REPO}:checked$')
                if then:
                    self.assertEqual(then.returncode, 0, report)
                dev, = boxes.values()
                self.assertEqual(dev['Id'], old_id, report)
                self.assertEqual(dev['Name'], '/dev', report)
                self.assertTrue(dev['State']['Running'], report)
                self.assertEqual(dev['HostConfig']['RestartPolicy']['Name'], 'always', report)
                if '没能把 :checked 指回它的镜像' not in first.stderr:
                    self.assertEqual(tags[f'{REPO}:checked'], OLD_IMAGE, report)

    def test_a_settle_cut_off_at_its_last_steps_is_named_with_the_commands_that_finish_it(self):
        # A power cut after the new container took the name and before its policy and the tag: under the name a
        # stopped container with policy no, and :checked not at its image.
        old_name, _, new = self.assert_rebuilt(self.host.run())
        self.host.docker('update', '--restart=no', 'dev')
        self.host.docker('stop', 'dev')
        self.host.docker('tag', OLD_IMAGE, f'{REPO}:checked')
        for args in ((), ('--check',)):
            result = self.host.run(*args)
            self.assertEqual(result.returncode, 1)
            self.assertIn(f'多半是上次重建或换回在它接过名字之后、设上重启策略之前被打断', result.stderr)
            fix = re.search(r'补完交接：(.*)', result.stderr)[1]
            self.assertEqual(fix, f'docker update --restart=always dev && docker start dev && docker exec dev docker-tun-status && '
                                  f'docker tag {new["Image"][len("sha256:"):]} {REPO}:checked')
            self.assertIn('刚启动时 docker-tun-status 可能要过一会儿才通过。补完交接：', result.stderr)
        done = self.host.shell(fix)
        self.assertEqual(done.returncode, 0, done.stderr)
        dev = self.host.box('dev')
        self.assertTrue(dev['State']['Running'])
        self.assertEqual(dev['HostConfig']['RestartPolicy']['Name'], 'always')
        self.assertEqual(self.host.tags()[f'{REPO}:checked'], new['Image'])
        # Policy always, stopped by hand while :checked lags (its tag had failed): only the general advice.
        self.host.docker('tag', OLD_IMAGE, f'{REPO}:checked')
        self.host.docker('stop', 'dev')
        result = self.host.run()
        self.assertIn('容器 dev 没有运行，先 docker start dev 再重建', result.stderr)
        self.assertNotIn('补完交接', result.stderr)
        self.host.docker('start', 'dev')
        self.host.docker('tag', new['Image'], f'{REPO}:checked')
        # Policy no by choice, stopped by a restart of the host: :checked is at its image, only the general advice.
        self.host.docker('update', '--restart=no', 'dev')
        self.host.docker('stop', 'dev')
        result = self.host.run()
        self.assertIn('容器 dev 没有运行，先 docker start dev 再重建', result.stderr)
        self.assertNotIn('补完交接', result.stderr)
        # A rollback to the container docwork.sh made, cut off the same way: named too.
        self.host.docker('update', '--restart=always', 'dev')
        self.host.docker('start', 'dev')
        self.assertEqual(self.host.run('--rollback', old_name).returncode, 0)
        self.host.docker('update', '--restart=no', 'dev')
        self.host.docker('stop', 'dev')
        self.host.docker('tag', new['Image'], f'{REPO}:checked')
        result = self.host.run()
        fix = re.search(r'补完交接：(.*)', result.stderr)[1]
        self.assertEqual(fix, f'docker update --restart=always dev && docker start dev && docker exec dev docker-tun-status && '
                              f'docker tag {OLD_IMAGE[len("sha256:"):]} {REPO}:checked')
        done = self.host.shell(fix)
        self.assertEqual(done.returncode, 0, done.stderr)
        dev = self.host.box('dev')
        self.assertEqual((dev['Id'], dev['State']['Running'], dev['HostConfig']['RestartPolicy']['Name']),
                         (self.host.old_id, True, 'always'))
        self.assertEqual(self.host.tags()[f'{REPO}:checked'], OLD_IMAGE)

    def test_a_kept_container_that_runs_while_the_name_does_not_is_named(self):
        # A rollback that kill -9 cut off while the kept container was on trial leaves it running under its dated
        # name, holding the ports and maybe serving: a rebuild and --check say so, and how to go on.
        old_name, _, new = self.assert_rebuilt(self.host.run())
        backups = self.host.home / 'docker-tun-backup'
        aside = ' '.join((backups / f'{old_name}.retired').read_text().split()[1:2])
        aside = time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime(int(aside)))
        self.host.docker('stop', 'dev')
        self.host.docker('start', old_name)
        self.host.edit(old_name, '/etc/served.conf', 'while it served\n')
        for args in ((), ('--check',)):
            result = self.host.run(*args)
            self.assertEqual(result.returncode, 1)
            self.assertIn(f'容器 dev 没有运行，以前重建留下的 {old_name} 却在运行，占着端口，可能正替 dev 服务', result.stderr)
            # What it changed since it stood aside, which dev lacks.
            self.assertIn(f'它自 {aside} 起在家目录以外改过 1 个文件或目录，dev 里没有，清单：{backups}/{old_name}.ran.changed。',
                          result.stderr)
            self.assertEqual((backups / f'{old_name}.ran.changed').read_text(), '/etc/served.conf\n')
            use = re.search(r'要用它：(.*)（通过 docker-tun-status 才接过名字，不通过时照旧以原名运行）；'
                            r'要用现在的 dev：先 docker stop (\S+)，再 docker start dev$', result.stderr, re.M)
            self.assertTrue(use, result.stderr)
            self.assertRegex(use[1], rf'^bash .*rebuild\.sh --name dev --rollback {old_name}$')
            self.assertEqual(use[2], old_name)
        with tempfile.TemporaryDirectory() as directory:     # using it, in a copy of the rehearsal
            copy = Rehearsal(directory)
            copy.take(self.host)
            done = copy.shell(use[1])
            self.assertEqual(done.returncode, 0, done.stderr)
            dev = copy.box('dev')
            self.assertEqual((dev['Id'], dev['State']['Running'], dev['HostConfig']['RestartPolicy']['Name']),
                             (self.host.old_id, True, 'always'))
            self.assertEqual(copy.tags()[f'{REPO}:checked'], OLD_IMAGE)
        # Or the one under the name.
        self.host.docker('stop', use[2])
        self.host.docker('start', 'dev')
        self.assertEqual(self.host.run().returncode, 0)
        # Nothing under the name: no start of what is not there.
        kept = sorted(name for name in self.host.boxes() if name != 'dev')
        self.host.docker('rm', '-f', 'dev')
        self.host.docker('start', kept[-1])
        result = self.host.run()
        self.assertEqual(result.returncode, 1)
        # It replaced nothing that a record names: no way back to name.
        self.assertRegex(result.stderr, rf'容器 dev 不存在，以前重建留下的 {kept[-1]} 却在运行，.*要用它：bash .* --rollback '
                                        rf'{kept[-1]}（dev 不存在，它直接接过名字）；不用它：先 docker stop {kept[-1]}，'
                                        r'再用 --rollback 换上别的保留容器（docker ps -a --filter name=dev- 查看）$')
        # Nor the one before it: a record names it as what took the name from the one after, but that was a rebuild,
        # not a rollback cut off. And a record that names another container gives way to the time in its name.
        self.host.docker('stop', kept[-1])
        self.host.docker('start', kept[0])
        record = backups / f'{kept[0]}.retired'
        record.write_text('0123456789ab 1796601630 2026-12-07 00:00:30 UTC\n' + record.read_text().splitlines()[1] + '\n')
        result = self.host.run()
        self.assertIn(f'不用它：先 docker stop {kept[0]}，再用 --rollback 换上别的保留容器', result.stderr)
        self.assertNotIn('要回到换回之前的', result.stderr)
        self.assertEqual(kept[0], 'dev-20261207T000001Z')
        self.assertIn('它自 2026-12-07 00:00:01 UTC 起在家目录以外改过', result.stderr)
        self.host.docker('stop', kept[0])
        self.host.docker('start', kept[-1])
        # One that failed its acceptance is no rollback's to take: only stopping it is offered.
        self.host.docker('stop', kept[-1])
        self.host.docker('rename', kept[-1], 'dev-failed-20261207T000000Z')
        self.host.docker('start', 'dev-failed-20261207T000000Z')
        result = self.host.run()
        self.assertIn('以前重建留下的 dev-failed-20261207T000000Z 却在运行', result.stderr)
        self.assertIn('不用它：先 docker stop dev-failed-20261207T000000Z，', result.stderr)
        self.assertNotIn('--rollback dev-failed-20261207T000000Z', result.stderr)
        self.assertNotIn('它自 ', result.stderr)
        # Stopped, it is not named as one that ran after it stood aside: it never had the name.
        self.host.docker('stop', 'dev-failed-20261207T000000Z')
        result = self.host.run('--check')
        self.assertIn(f'注意：以前重建留下的 {kept[0]} 退下之后又运行过', result.stderr)
        self.assertNotIn('dev-failed-20261207T000000Z 退下之后', result.stderr)

    def test_a_rollback_with_another_kept_container_running_changes_nothing(self):
        # A rollback cut off after the current container stepped aside leaves the kept one running under its dated
        # name, holding the ports, maybe serving.
        first, _, _ = self.assert_rebuilt(self.host.run())
        self.assertEqual(self.host.run().returncode, 0)
        second, = [name for name in self.host.boxes() if name not in ('dev', first)]
        self.host.docker('rm', '-f', 'dev')
        self.host.docker('start', second)
        self.host.edit(second, '/etc/while-serving.conf', 'served\n')
        before = self.host.boxes()
        self.host.forget_calls()
        result = self.host.run('--rollback', first)
        self.assertEqual(result.returncode, 1)
        self.assertRegex(result.stderr, f'以前重建留下的 {second} 在运行，占着端口，可能正替 dev 服务（上次换回被 kill -9 打断时会这样）。'
                                        f'它自 [-0-9: ]+ UTC 起在家目录以外改过 1 个文件或目录，dev 里没有，清单：\\S+/{second}\\.ran\\.changed。'
                                        f'要换回 {first}：先 docker stop {second}，再运行本命令；要改用它：')
        self.assertEqual((self.host.home / 'docker-tun-backup' / f'{second}.ran.changed').read_text(), '/etc/while-serving.conf\n')
        self.assertEqual(self.host.boxes(), before)
        self.assertFalse({'rename', 'update', 'start', 'stop'} & set(self.host.verbs()))
        use = re.search(r'要改用它：(.*)', result.stderr)[1]
        self.assertRegex(use, rf'^bash .*rebuild\.sh --name dev --rollback {second}$')
        with tempfile.TemporaryDirectory() as directory:     # one that failed its acceptance is not offered
            copy = Rehearsal(directory)
            copy.take(self.host)
            copy.docker('rename', second, 'dev-failed-20261207T000000Z')
            refused = copy.run('--rollback', first)
            self.assertEqual(refused.returncode, 1)
            self.assertIn('以前重建留下的 dev-failed-20261207T000000Z 在运行，占着端口', refused.stderr)
            self.assertNotIn('要改用它', refused.stderr)
        with tempfile.TemporaryDirectory() as directory:     # using it, in a copy: not stopped by itself
            copy = Rehearsal(directory)
            copy.take(self.host)
            done = copy.shell(use)
            self.assertEqual(done.returncode, 0, done.stderr)
            dev = copy.box('dev')
            self.assertEqual((dev['Id'], dev['State']['Running'], dev['HostConfig']['RestartPolicy']['Name']),
                             (before[second]['Id'], True, 'always'))
            self.assertEqual(copy.tags()[f'{REPO}:checked'], before[second]['Image'])
        # With a stopped container under the name: the same; using it sets that one aside.
        self.host.docker('create', '--name', 'dev', *DOCWORK[:-2], f'{REPO}:checked')
        held = self.host.box('dev')['Id']
        result = self.host.run('--rollback', first)
        self.assertEqual(result.returncode, 1)
        self.assertIn(f'要换回 {first}：先 docker stop {second}，再运行本命令；要改用它：', result.stderr)
        done = self.host.shell(re.search(r'要改用它：(.*)', result.stderr)[1])
        self.assertEqual(done.returncode, 0, done.stderr)
        boxes = self.host.boxes()
        self.assertEqual(boxes['dev']['Id'], before[second]['Id'])
        # It takes the policy of the one it replaces, created here with none, and says so.
        self.assertEqual(boxes['dev']['HostConfig']['RestartPolicy']['Name'], 'no')
        self.assertIn('恢复：docker update --restart=always dev', done.stderr)
        aside, = [name for name, box in boxes.items() if box['Id'] == held]
        self.assertEqual(boxes[aside]['HostConfig']['RestartPolicy']['Name'], 'no')

    def test_a_kept_container_on_trial_does_not_start_with_docker(self):
        # Kept with policy always (set by hand): on trial it has no, so that a run cut off then and a restart of
        # Docker do not start the two together.
        old_name, _, _ = self.assert_rebuilt(self.host.run())
        self.host.docker('update', '--restart=always', old_name)
        with tempfile.TemporaryDirectory() as directory:
            counting = Rehearsal(directory)
            self.assertEqual(counting.run().returncode, 0)
            kept, = [name for name in counting.boxes() if name != 'dev']
            counting.docker('update', '--restart=always', kept)
            counting.forget_calls()
            self.assertEqual(counting.run('--rollback', kept).returncode, 0)
            back = counting.box('dev')['Id']
            trial = counting.calls().index(['exec', back, 'docker-tun-status'])
        self.host.forget_calls()                # faults count the calls of the rehearsal
        result = self.host.run('--rollback', old_name, FAULT=f'{trial} kill', tidy=False)
        self.assertEqual(result.returncode, -signal.SIGKILL)
        self.assertIn(f'{old_name} 的重启策略原是 always，改为 no', result.stderr)
        policies = {name: box['HostConfig']['RestartPolicy']['Name'] for name, box in self.host.boxes().items()}
        self.assertEqual(policies, {'dev': 'always', old_name: 'no'})

    def test_rollback_refuses_containers_it_did_not_leave(self):
        result = self.host.run('--rollback', 'dev-20261201T000000Z')
        self.assertEqual(result.returncode, 1)
        self.assertIn('没有容器 dev-20261201T000000Z。上次换回若在交接时被打断，它可能已经改名为 dev', result.stderr)
        self.host.docker('create', '--name', 'other', f'{REPO}:checked')
        self.host.docker('create', '--name', 'dev-failed-20261207T000009Z', f'{REPO}:checked')
        self.host.docker('create', '--name', 'dev-20261207T000009Z-x', f'{REPO}:checked')
        for other in ('other', 'dev-failed-20261207T000009Z', 'dev-20261207T000009Z-x', 'missing'):
            with self.subTest(other):
                result = self.host.run('--rollback', other)
                self.assertEqual(result.returncode, 1)
                self.assertIn('不是重建时留下的容器' if other != 'missing' else '没有容器', result.stderr)
                self.assertEqual(self.host.box('dev')['Id'], self.host.old_id)
                self.assertTrue(self.host.box('dev')['State']['Running'])
        for args in (['--rollback', 'x', '--check'], ['--rollback', 'x', '--flatten'], ['--rollback', 'x', '--core', 'y'],
                     ['--bogus']):
            with self.subTest(args):
                result = self.host.run(*args)
                self.assertNotEqual(result.returncode, 0)
        # A kept container removed by hand: its record stays, of a container that is not the one under the name.
        self.setUp()
        old_name, _, new = self.assert_rebuilt(self.host.run())
        self.host.docker('rm', old_name)
        result = self.host.run('--rollback', old_name)
        self.assertEqual(result.returncode, 1)
        self.assertIn(f'没有容器 {old_name}。上次换回若在交接时被打断，它可能已经改名为 dev', result.stderr)
        self.assertEqual(self.host.box('dev')['Id'], new['Id'])

    def test_a_rollback_cut_off_anywhere_ends_as_before_and_can_be_run_again(self):
        def rebuilt(directory):
            host = Rehearsal(directory)
            result = host.run()
            self.assertEqual(result.returncode, 0, result.stderr)
            aside, = [name for name in host.boxes() if name != 'dev']
            host.forget_calls()
            return host, aside

        with tempfile.TemporaryDirectory() as directory:
            host, aside = rebuilt(directory)
            self.assertEqual(host.run('--rollback', aside).returncode, 0)
            calls = host.calls()
            count = len(calls)
            accepted = calls.index(next(call for call in calls if call[0] == 'update'))
            stopped = [call[0] for call in calls].index('stop')

        def attempt(case):
            index, kind = case
            with tempfile.TemporaryDirectory() as directory:
                host, aside = rebuilt(directory)
                new_id = host.box('dev')['Id']
                first = host.run('--rollback', aside, FAULT=f'{index} {kind}')
                middle = host.boxes()
                again = host.run('--rollback', aside) if first.returncode else None
                return case, first, middle, again, host.boxes(), host.tags(), host.old_id, new_id, aside

        cases = [(index, kind) for index in range(count) for kind in ('fail', 'late', 'signal')]
        with ThreadPoolExecutor(8) as pool:
            outcomes = list(pool.map(attempt, cases))
        for (index, kind), first, middle, again, boxes, tags, old_id, new_id, aside in outcomes:
            with self.subTest(call=index, kind=kind):
                report = first.stderr + (again.stderr if again else '')
                if kind == 'signal' and index >= accepted:
                    self.assertEqual(first.returncode, 0, report)
                if first.returncode:
                    # As before the rollback: the rebuilt container runs under the name, the old one waits aside.
                    if kind == 'signal':
                        self.assertEqual(first.returncode, 143, report)
                        self.assertRegex(first.stderr, r'收到 SIGTERM.*(停了下来，现有容器没有改动|替换没有完成)')
                    if index >= stopped:
                        self.assertRegex(first.stderr, r'原来的 dev 已经回来|没能完全换回。请执行：')
                    current = middle.pop('dev')
                    self.assertEqual(current['Id'], new_id, report)
                    self.assertTrue(current['State']['Running'], report)
                    self.assertEqual(current['HostConfig']['RestartPolicy']['Name'], 'always', report)
                    self.assertEqual(list(middle), [aside], report)
                    self.assertEqual(middle[aside]['Id'], old_id, report)
                    self.assertFalse(middle[aside]['State']['Running'], report)
                    self.assertEqual(middle[aside]['HostConfig']['RestartPolicy']['Name'], 'no', report)
                    self.assertEqual(again.returncode, 0, report)
                dev = boxes.pop('dev')
                self.assertEqual(dev['Id'], old_id, report)
                self.assertTrue(dev['State']['Running'], report)
                self.assertEqual(dev['HostConfig']['RestartPolicy']['Name'], 'always', report)
                (name, rebuilt_box), = boxes.items()
                self.assertRegex(name, r'^dev-\d{8}T\d{6}Z$')
                self.assertEqual(rebuilt_box['Id'], new_id, report)
                self.assertFalse(rebuilt_box['State']['Running'], report)
                self.assertEqual(rebuilt_box['HostConfig']['RestartPolicy']['Name'], 'no', report)
                done = again or first
                if '没能把 :checked 指回它的镜像' not in done.stderr:
                    self.assertEqual(tags[f'{REPO}:checked'], OLD_IMAGE, report)
                    self.assertIn(f'重启策略 always；{REPO}:checked 指向它的镜像。', done.stdout, report)
                else:
                    self.assertIn('重启策略 always；:checked 没有改指，见上面的命令。', done.stdout, report)


class ToolTests(unittest.TestCase):
    """The parts of rebuild.sh that read docker inspect output, and its scripts for the container, on their own."""

    @classmethod
    def setUpClass(cls):
        text = (SOURCE / 'rebuild.sh').read_text()
        cls.tool_source = re.search(r"<<'PY'\n(.*?)\nPY\n", text, re.S)[1]
        cls.directory = tempfile.TemporaryDirectory()
        cls.tool = Path(cls.directory.name) / 'tool.py'
        cls.tool.write_text(cls.tool_source)

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def tool_run(self, *args, box=None):
        path = Path(self.directory.name) / 'box.json'
        path.write_text(json.dumps([box]))
        return subprocess.run([sys.executable, '-I', str(self.tool), *args, str(path)], capture_output=True)

    def flags(self, host, config=None):
        box = {'Id': 'a' * 64, 'HostConfig': host, 'Config': config or {}}
        result = self.tool_run('flags', box=box)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.decode().split('\0')[:-1]

    def test_publish_takes_every_form_of_a_binding(self):
        bindings = {'22/tcp': [{'HostIp': '', 'HostPort': '16798'}, {'HostIp': '127.0.0.1', 'HostPort': '2222'},
                               {'HostIp': '::1', 'HostPort': '2223'}],
                    '53/udp': [{'HostIp': '', 'HostPort': ''}], '80/tcp': [{'HostIp': '10.0.0.1', 'HostPort': ''}]}
        self.assertEqual(self.flags({'PortBindings': bindings}), [
            '--publish', '16798:22/tcp', '--publish', '127.0.0.1:2222:22/tcp', '--publish', '[::1]:2223:22/tcp',
            '--publish', '53/udp', '--publish', '10.0.0.1::80/tcp'])

    def test_hostname_is_always_kept(self):
        self.assertEqual(self.flags({}, {'Hostname': 'a' * 12}), ['--hostname', 'a' * 12])
        self.assertEqual(self.flags({}, {'Hostname': 'box', 'Domainname': 'lan'}),
                         ['--hostname', 'box', '--domainname', 'lan'])

    def test_settings_with_daemon_defaults_are_spelled_out(self):
        host = {'LogConfig': {'Type': 'json-file', 'Config': {'max-size': '10m'}}, 'IpcMode': 'shareable',
                'CgroupnsMode': 'host', 'ShmSize': 67108864, 'Runtime': 'runc', 'Init': False, 'Privileged': False}
        self.assertEqual(self.flags(host), ['--log-driver', 'json-file', '--log-opt', 'max-size=10m', '--ipc',
                                            'shareable', '--cgroupns', 'host', '--runtime', 'runc', '--shm-size',
                                            '67108864', '--init=false'])

    def test_flags_carry_switches_of_the_old_container(self):
        self.assertEqual(self.flags({'PublishAllPorts': True, 'ReadonlyRootfs': True, 'Init': True},
                                    {'Tty': True, 'OpenStdin': True, 'StopTimeout': 30}),
                         ['--init', '--publish-all', '--read-only', '--tty', '--interactive', '--stop-timeout', '30'])
        self.assertEqual(self.flags({'Init': None}, {'StopTimeout': 0}), ['--stop-timeout', '0'])

    def test_import_changes_escape_what_the_builder_would_expand(self):
        box = {'Config': {'Env': ['A=x "y" \\z $HOME'], 'Cmd': ['bash'], 'Labels': {'a "b"': 'c $d'},
                          'ExposedPorts': {'22/tcp': {}}}}
        result = self.tool_run('changes', box=box)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.decode().split('\0')[:-1], [
            '--change', 'ENV A="x \\"y\\" \\\\z \\$HOME"', '--change', 'LABEL "a \\"b\\""="c \\$d"',
            '--change', 'EXPOSE 22/tcp'])
        for config in ({'StopSignal': 'SIGINT'}, {'OnBuild': ['RUN true']}, {'Env': ['A=a\nb']}, {'User': 'a b'}):
            with self.subTest(config):
                self.assertEqual(self.tool_run('changes', box={'Config': config}).returncode, 1)

    def test_compare_treats_empty_values_alike_and_names_the_rest(self):
        old = {'Id': 'a' * 64, 'Image': 'sha256:new', 'HostConfig': {'CapDrop': None, 'Memory': 0, 'RestartPolicy': 1},
               'Config': {'Hostname': 'a' * 12, 'Env': []}, 'Mounts': [], 'NetworkSettings': {'Networks': {'bridge': {}}}}
        new = {'Id': 'b' * 64, 'Image': 'sha256:new', 'HostConfig': {'CapDrop': [], 'Memory': 0, 'RestartPolicy': 2},
               'Config': {'Hostname': 'a' * 12, 'Env': None}, 'Mounts': None, 'NetworkSettings': {'Networks': {'bridge': {}}}}
        directory = Path(self.directory.name)
        (directory / 'old.json').write_text(json.dumps([old]))
        (directory / 'new.json').write_text(json.dumps([new]))
        compare = [sys.executable, '-I', str(self.tool), 'compare', str(directory / 'old.json'), str(directory / 'new.json')]
        self.assertEqual(subprocess.run([*compare, 'sha256:new'], capture_output=True).returncode, 0)
        new['HostConfig']['Memory'] = 1
        new['Config']['Hostname'] = 'b' * 12
        (directory / 'new.json').write_text(json.dumps([new]))
        result = subprocess.run([*compare, 'sha256:other'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        for part in ('HostConfig.Memory', 'Config.Hostname', '镜像 sha256:new'):
            self.assertIn(part, result.stderr)

    def test_state_addresses_and_command_of_a_container(self):
        box = {'Id': 'a' * 64, 'Name': '/dev', 'State': {'Running': False},
               'HostConfig': {'RestartPolicy': {'Name': 'on-failure', 'MaximumRetryCount': 3}},
               'Config': {'Cmd': ['--level', 'a b']},
               'NetworkSettings': {'Networks': {'bridge': {'IPAddress': '172.17.0.2'}, 'none': {'IPAddress': ''}}}}
        line = ('a' * 64 + ' dev false on-failure:3\n').encode()
        self.assertEqual(self.tool_run('state', box=box).stdout, line)
        piped = subprocess.run([sys.executable, '-I', str(self.tool), 'state', '-'], input=json.dumps([box]).encode(),
                               capture_output=True)
        self.assertEqual(piped.stdout, line)
        self.assertEqual(self.tool_run('addresses', box=box).stdout, b'172.17.0.2\n')
        self.assertEqual(self.tool_run('cmd', box=box).stdout, b'--level\0a b\0')
        box['Config']['Cmd'] = None
        self.assertEqual(self.tool_run('cmd', box=box).stdout, b'')

    def test_xattr_script_names_acls_apart_from_other_attributes(self):
        text = (SOURCE / 'rebuild.sh').read_text()
        script = re.search(r"^xattr_script='(.*?)'$", text, re.S | re.M)[1]
        undefined = 0xFFFFFFFF
        acl = struct.pack('<I', 2) + b''.join(struct.pack('<HHI', *entry) for entry in (
            (0x01, 6, undefined), (0x02, 7, os.getuid()), (0x04, 4, undefined), (0x10, 7, undefined),
            (0x20, 4, undefined)))
        with tempfile.TemporaryDirectory() as root:
            tree = Path(root)
            for path in ('plain', 'shared/file', 'tagged'):
                (tree / path).parent.mkdir(parents=True, exist_ok=True)
                (tree / path).write_text(path)
            try:
                os.setxattr(tree / 'tagged', 'user.origin', b'web')
                os.setxattr(tree / 'shared', 'system.posix_acl_access', acl)
            except OSError as error:
                self.skipTest(f'no extended attributes here: {error}')
            result = subprocess.run([sys.executable, '-I', '-c', script, root], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(sorted(result.stdout.splitlines()),
                             [f'acl "{root}/shared" system.posix_acl_access', f'xattr "{root}/tagged" user.origin'])

    def test_layers_of_an_image(self):
        self.assertEqual(self.tool_run('layers', box={'RootFS': {'Layers': ['a', 'b', 'c']}}).stdout, b'3\n')
        self.assertEqual(self.tool_run('layers', box={}).stdout, b'0\n')

    def test_finished_reads_the_time_a_container_stopped(self):
        box = {'State': {'FinishedAt': '2026-12-07T14:02:30.123456789Z'}}
        self.assertEqual(self.tool_run('finished', box=box).stdout, b'1796652150 2026-12-07 14:02:30 UTC\n')
        for never in ('0001-01-01T00:00:00Z', '', None):
            with self.subTest(never):
                result = self.tool_run('finished', box={'State': {'FinishedAt': never}})
                self.assertEqual((result.returncode, result.stdout), (0, b''))

    def test_created_reads_the_time_an_image_was_made_in_any_offset(self):
        for text in ('2026-12-07T14:02:30Z', '2026-12-07T22:02:30.5+08:00', '2026-12-07T09:32:30-04:30'):
            with self.subTest(text):
                self.assertEqual(self.tool_run('created', box={'Created': text}).stdout,
                                 b'1796652150 2026-12-07 14:02:30 UTC\n')
        for never in ('0001-01-01T00:00:00Z', '', None, '2026-12-07 14:02:30', '2026-12-07T14:02:30Zjunk'):
            with self.subTest(never):
                result = self.tool_run('created', box={'Created': never})
                self.assertEqual((result.returncode, result.stdout), (0, b''))

    def test_facts_script_reads_each_group_of_files_and_tolerates_missing_ones(self):
        """The script itself, run by sh against a tree in place of /."""
        text = (SOURCE / 'rebuild.sh').read_text()
        script = re.search(r"^facts_script='(.*?)'$", text, re.S | re.M)[1]
        with tempfile.TemporaryDirectory() as root:
            local = re.sub(r'(?<![\w.])/(etc|var|usr|tmp)(?=[/\s")])', lambda match: root + match[0], script)
            self.assertNotRegex(local.replace(root, 'ROOT'), r'(?<!ROOT)/(etc|var|usr|tmp)\b')   # every path moved
            tree = Path(root)
            (tree / 'tmp').mkdir()
            (tree / 'tmp').chmod(0o1777)

            def run():
                result = subprocess.run(['sh', '-c', local], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                return dict(line.split(' ', 1) if ' ' in line else (line, '') for line in result.stdout.splitlines()
                            if not line.startswith('key '))

            empty = run()        # nothing there yet: each line still printed, missing files read as empty
            self.assertEqual(sorted(empty), ['accounts', 'core', 'cron', 'packages', 'ping', 'proxy', 'sshd', 'sudo',
                                             'tmp'])
            self.assertEqual(empty['tmp'], '1777')
            groups = {'accounts': ['etc/passwd', 'etc/shadow', 'etc/group', 'etc/gshadow'],
                      'sudo': ['etc/sudoers', 'etc/sudoers.d/dev'],
                      'sshd': ['etc/ssh/sshd_config', 'etc/ssh/sshd_config.d/local.conf'],
                      'cron': ['etc/crontab', 'etc/cron.d/job', 'var/spool/cron/crontabs/dev'],
                      'packages': ['var/lib/dpkg/status'],
                      'proxy': ['etc/sing-box/docker-tun.json'],
                      'core': ['usr/local/bin/sing-box']}
            before = empty
            for group, paths in groups.items():
                for path in paths:
                    with self.subTest(path):
                        (tree / path).parent.mkdir(parents=True, exist_ok=True)
                        (tree / path).write_text(path)
                        after = run()
                        self.assertNotEqual(after[group], before[group])
                        self.assertEqual({key: value for key, value in after.items() if key != group},
                                         {key: value for key, value in before.items() if key != group})
                        before = after
            (tree / 'etc/ssh').mkdir(exist_ok=True)
            (tree / 'etc/ssh/ssh_host_ed25519_key.pub').write_text('ssh-ed25519 AAAA host\n')
            result = subprocess.run(['sh', '-c', local], capture_output=True, text=True)
            self.assertIn('key ssh-ed25519 AAAA host\n', result.stdout)

    def test_changed_script_lists_what_changed_after_the_snapshot_but_what_is_meant_to_change(self):
        """The script itself, run by sh against a tree in place of /."""
        text = (SOURCE / 'rebuild.sh').read_text()
        script = re.search(r"^changed_script='(.*?)'$", text, re.M)[1]
        with tempfile.TemporaryDirectory() as root:
            # Docker's own files and the home directory are mounts, which the listing leaves out.
            mountinfo = Path(root) / 'mountinfo'
            mountinfo.write_text(f'1 0 0:1 / / rw - overlay overlay rw\n2 1 8:1 /x {root}/etc/hostname rw - ext4 /dev/x rw\n')
            local = script.replace('find / ', f'find {root} ', 1).replace('-path /', f'-path {root}/')
            local = local.replace('/proc/self/mountinfo', str(mountinfo))
            self.assertEqual(local.count(root), 10)
            tree = Path(root)
            changed = ['etc/hosts.allow', 'etc/hostname', 'root/.bashrc', 'proc/1/stat', 'sys/kernel/x', 'dev/x',
                       'run/sshd.pid', 'tmp/a', 'var/tmp/b', 'var/log/syslog', 'var/cache/apt/c']
            for path in changed + ['usr/lib/x/old']:
                (tree / path).parent.mkdir(parents=True, exist_ok=True)
                (tree / path).write_text('old')
            (tree / 'usr/lib/y').mkdir()
            start = time.time()
            epoch = int(start) + 1
            time.sleep(epoch - start + 0.05)
            for path in changed:
                (tree / path).write_text('new')
            (tree / 'usr/lib/y/new').write_text('new')
            result = subprocess.run(['sh', '-c', local, 'sh', str(epoch)], capture_output=True, text=True)
            lines = result.stdout.splitlines()
            self.assertEqual(lines[-1], '#end')
            listed = {line[len(root) + 1:] for line in lines[:-1] if line != str(mountinfo)}
            self.assertEqual(listed, {'etc/hosts.allow', 'root/.bashrc', 'usr/lib/y', 'usr/lib/y/new'}, result.stderr)
            # A directory find cannot read: what it could list, then the mark that the listing is incomplete.
            (tree / 'usr/lib/locked').mkdir()
            (tree / 'usr/lib/locked').chmod(0)
            try:
                result = subprocess.run(['sh', '-c', local, 'sh', str(epoch)], capture_output=True, text=True)
            finally:
                (tree / 'usr/lib/locked').chmod(0o755)
            lines = result.stdout.splitlines()
            if os.geteuid():                        # root reads it anyway
                self.assertEqual(lines[-2:], ['#incomplete', '#end'])
                self.assertIn(f'{root}/root/.bashrc', lines)
            # An epoch that is not a number: find fails, and the listing says so.
            result = subprocess.run(['sh', '-c', local, 'sh', 'nonsense'], capture_output=True, text=True)
            self.assertEqual(result.stdout.splitlines()[-2:], ['#incomplete', '#end'])

    def test_host_side_code_stays_within_python_3_6_and_bash(self):
        ast.parse(self.tool_source, feature_version=(3, 6))
        subprocess.run(['bash', '-n', str(SOURCE / 'rebuild.sh')], check=True)


if __name__ == '__main__':
    unittest.main()
