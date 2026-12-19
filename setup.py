#!/usr/bin/env python3
# -*- coding: utf-8 -*-

# Shinken setup shim.
#
# Static metadata (name, version, dependencies, classifiers, scripts)
# lives in pyproject.toml. This file only keeps what cannot be declared
# statically: the platform-dependent data_files layout and the
# post_install command that generates configuration/init files from
# templates.
#
# Build targets: AlmaLinux 8/9/10, Debian 11/12/13 (systemd), with
# Python 3.12+ (in AppStream on AlmaLinux 8.10/9, platform Python on
# 10, installed alongside on Debian 11/12).

import os
import re
import sys
from itertools import chain

try:
    import pwd
    import grp
except ImportError:
    # don't expect to have this on windows :)
    pwd = grp = None

from setuptools import Command
from setuptools import setup


###############################################################################
#
# Utility functions
#

def update_file_with_string(infilename, outfilename, matches, new_strings):
    """
    Replaces strings by regex from infilename to outfilename

    :param str infilename: The input file to read and replace strings in
    :param str outfilename: The output file to write to
    :param list matches: The regex matches to replace
    :param list new_strings: String replacement per regex
    """
    with open(infilename, "rb") as f:
        buf = []
        for r in f:
            r = r.decode("utf-8").strip()
            for match, new_string in zip(matches, new_strings):
                r = (re.sub(match, new_string, r))
            buf.append(r)
    with open(outfilename, "wb") as f:
        f.write("\n".join(buf).encode("utf-8"))


def get_uid(username):
    """
    Returns the username's uid, or None if it does not exist

    :param str username: The username to look for
    """
    try:
        return pwd.getpwnam(username)[2]
    except KeyError as exp:
        return None


def get_gid(groupname):
    """
    Returns the group's gid, or None if it does not exist

    :param str groupname: The username to look for
    """
    try:
        return grp.getgrnam(groupname)[2]
    except KeyError as exp:
        return None


def get_init_system():
    """
    Return the init system name
    """
    if not os.path.isfile("/proc/1/comm"):
        return "sysv"
    with open("/proc/1/comm", "r") as f:
        init = f.read().strip()
    if init == "systemd":
        return init
    else:
        return "sysv"


###############################################################################
#
# Default paths
#
###############################################################################

shinken_services = [
    'arbiter',
    'broker',
    'poller',
    'reactionner',
    'receiver',
    'scheduler'
]

# Installation paths for the supported build targets (AlmaLinux and
# Debian family). Other platforms are not supported anymore.
if os.path.isfile('/etc/redhat-release'):
    default_paths = {
        'sysv':     "/etc/init.d",
        'default':  "/etc/sysconfig",
        'libexec':  "/usr/local/libexec/shinken/plugins",
        'modules':  "/usr/local/lib/shinken/modules",
        'share':    "/usr/local/share/shinken",
        'examples': "/usr/local/share/doc/shinken/examples",
        'doc':      "/usr/local/share/doc/shinken",
        'etc':      "/etc/shinken",
        'var':      "/var/lib/shinken",
        'run':      "/var/run/shinken",
        'log':      "/var/log/shinken",
    }
elif os.path.isfile('/etc/debian_version'):
    default_paths = {
        'sysv':     "/etc/init.d",
        'default':  "/etc/default",
        'libexec':  "/usr/local/libexec/shinken/plugins",
        'modules':  "/usr/local/lib/shinken/modules",
        'share':    "/usr/local/share/shinken",
        'examples': "/usr/local/share/doc/shinken/examples",
        'doc':      "/usr/local/share/doc/shinken",
        'etc':      "/etc/shinken",
        'var':      "/var/lib/shinken",
        'run':      "/var/run/shinken",
        'log':      "/var/log/shinken",
    }
elif 'linux' in sys.platform:
    default_paths = {
        'sysv':     "/etc/init.d",
        'default':  "/etc/default",
        'libexec':  "/usr/local/libexec/shinken/plugins",
        'modules':  "/usr/local/lib/shinken/modules",
        'share':    "/usr/local/share/shinken",
        'examples': "/usr/local/share/doc/shinken/examples",
        'doc':      "/usr/local/share/doc/shinken",
        'etc':      "/etc/shinken",
        'var':      "/var/lib/shinken",
        'run':      "/var/run/shinken",
        'log':      "/var/log/shinken",
    }
else:
    raise Exception("Unsupported platform, sorry (targets: AlmaLinux 8/9/10, Debian 11/12/13)")

if os.getenv("VIRTUAL_ENV"):
    root = os.getenv("VIRTUAL_ENV")
    default_paths.update({
        'default':  os.path.join(root, "etc", "default"),
        'libexec':  os.path.join(root, "libexec", "shinken", "plugins"),
        'modules':  os.path.join(root, "lib", "shinken", "modules"),
        'share':    os.path.join(root, "share", "shinken"),
        'examples': os.path.join(root, "share", "doc", "shinken", "examples"),
        'doc':      os.path.join(root, "share", "doc", "shinken"),
        'etc':      os.path.join(root, "etc", "shinken"),
        'var':      os.path.join(root, "var", "lib", "shinken"),
        'run':      os.path.join(root, "var", "run", "shinken"),
        'log':      os.path.join(root, "var", "log", "shinken"),
    })

###############################################################################
#
# Init related files
#
###############################################################################

if get_init_system() == "systemd":
    init_files = [
        'bin/systemd/shinken-%s.service.in' % service
        for service in shinken_services
    ]
    data_files = [(
        os.path.join(default_paths['examples'], 'systemd'),
        init_files
    )]
    default_files = [
        'bin/default/shinken-%s.in' % service
        for service in shinken_services
    ]
    data_files.append((
        os.path.join(default_paths['examples'], 'default'),
        default_files
    ))
elif get_init_system() == "sysv":
    init_files = ['bin/init.d/shinken.in']
    init_files.extend([
        'bin/init.d/shinken-%s' % service for service in shinken_services
    ])
    data_files = [(
        os.path.join(default_paths['examples'], 'init.d'),
        init_files
    )]
    # warning: The default file will be generated a bit later
    default_files = ['bin/default/shinken.in']
    data_files.append((
        os.path.join(default_paths['examples'], 'default'),
        default_files
    ))
else:
    data_files = []

###############################################################################
#
# Daemon and and shinken configuration files processing
#
###############################################################################

## get all files + under-files in etc/ except daemons folder
for path, subdirs, files in os.walk('etc'):
    dirname = os.path.join(default_paths['examples'], path)
    if not files:
        data_files.append((dirname, []))
        continue
    for name in files:
        data_files.append((dirname, [os.path.join(path, name)]))

###############################################################################
#
# Modules, inventory, doc, ...
#
###############################################################################

# Modules, doc, inventory and cli are always installed
paths = ('inventory', 'cli')
dist = {}
for path, subdirs, files in chain.from_iterable(os.walk(patho) for patho in paths):
    for name in files:
        dirname = os.path.join(default_paths['var'], path)
        data_files.append((
            dirname, [os.path.join(path, name)]
        ))

for path, subdirs, files in os.walk('share'):
    for name in files:
        dirname = os.path.dirname(os.path.join(
            default_paths['share'],
            re.sub(r"^(share\/|share$)", "", path)
        ))
        data_files.append((
            dirname, [os.path.join(path, name)]
        ))

for path, subdirs, files in os.walk('doc'):
    for name in files:
        dirname = os.path.dirname(os.path.join(
            default_paths['doc'],
            re.sub(r"^(doc\/|doc$)", "", path)
        ))
        data_files.append((
            dirname, [os.path.join(path, name)]
        ))

for path, subdirs, files in os.walk('modules'):
    for name in files:
        dirname = os.path.dirname(os.path.join(
            default_paths['modules'],
            re.sub(r"^(modules\/|modules$)", "", path)
        ))
        data_files.append((
            dirname, [os.path.join(path, name)]
        ))

for path, subdirs, files in os.walk('libexec'):
    for name in files:
        dirname = os.path.dirname(os.path.join(
            default_paths['libexec'],
            re.sub(r"^(libexec\/|libexec$)", "", path)
        ))
        data_files.append((
            dirname, [os.path.join(path, name)]
        ))

###############################################################################
#
# Run related files
#
###############################################################################

data_files.append((default_paths['run'], []))
data_files.append((default_paths['log'], []))

###############################################################################
#
# Post install command and actions
#
###############################################################################

class post_install(Command):
    """
    A custom command to execute post-install actions
    """

    description = 'Run shinken post-install actions, such as templates ' \
            'processing and permissions enforcement'
    user_options = [
        # The format is (long option, short option, description).
        ('install-conf', None, 'Install shinken configuration from examples'),
        ('install-default', None, 'Install shinken default files from examples'),
        ('install-init', None, 'Install shinken init files from examples'),
        (
            'confdir=',
            'c',
            'The configuration directory to alter (defaults to %s)' %
            default_paths['etc']
        ),
        (
            'defaultdir=',
            'f',
            'The environment files director for init system (defaults to %s)' %
            default_paths['default']
        ),
        ('user=', 'u', 'User to run Shinken under (defaults to shinken)'),
        ('group=', 'g', 'User to run Shinken under (defaults to shinken)'),
        (
            'modules=',
            'm',
            'Path the modules should be placed into (defaults to %s)' %
            default_paths['modules']
        ),
        (
            'workdir=',
            'w',
            'The shinken work directory (defaults to %s)' %
            default_paths['var']
        ),
        (
            'lockdir=',
            'x',
            'The shinken service lock directory (defaults to %s)' %
            default_paths['run']
        ),
        (
            'logdir=',
            'l',
            'The shinken log directory (defaults to %s)' %
            default_paths['log']
        ),
    ]
    boolean_options = ['install-conf', 'install-default', 'install-init']

    def initialize_options(self):
        """
        Set default values for options.
        """
        # Each user option must be listed here with their default value.
        self.install_dir = None
        self.install_conf = None
        self.install_default = None
        self.install_init = None
        self.user = 'shinken'
        self.group = 'shinken'
        self.confdir = default_paths['etc']
        self.defaultdir = default_paths['default']
        self.modules = default_paths['modules']
        self.workdir = default_paths['var']
        self.lockdir = default_paths['run']
        self.logdir = default_paths['log']

    def finalize_options(self):
        """
        Post-process options.
        """
        assert get_uid(self.user) is not None, ('Unknown user %s.' % self.user)
        assert get_gid(self.group) is not None, ('Unknown group %s.' % self.group)
        self.set_undefined_options(
            'install', ('install_scripts', 'install_dir'),
        )

    def generate_default_files(self):
        """
        Generate default/environment files sourced by init scripts or
        systemd unit files from templates
        """
        # The default file must have good values for the directories:
        # etc, var and where to push scripts that launch the app.
        # The `default_files` variable has been set above while genetating the
        # `data_files` list.
        default_templates = [
            os.path.join(default_paths['examples'], re.sub(r'^bin/', '', d))
            for d in default_files
        ]
        for default_template in default_templates:
            with open(default_template, "rb") as f:
                buf = f.read().decode("utf-8")
            # substitute
            buf = buf.replace("$ETC$", self.confdir)
            buf = buf.replace("$VAR$", self.workdir)
            buf = buf.replace("$RUN$", self.lockdir)
            buf = buf.replace("$LOG$", self.logdir)
            buf = buf.replace("$SCRIPTS_BIN$", self.install_dir.rstrip("/"))
            # write out the new file
            target = re.sub(r'\.in$', '', default_template)
            with open(target, "wb") as f:
                f.write(buf.encode("utf-8"))

    def install_default_files(self):
        """
        Install default/environment files sourced by init scripts or
        systemd unit files previously generated
        """
        for filename in [os.path.basename(i) for i in default_files]:
            default_src = re.sub(r'\.in$', '', os.path.join(
                default_paths['examples'],
                'default',
                filename))
            default_dir = self.defaultdir
            self.mkpath(default_dir)
            self.copy_file(default_src, default_dir)

    def generate_init_files(self):
        """
        Generates the initscripts or systemd unit files from templates
        """
        init_templates = [
            os.path.join(default_paths['examples'], re.sub(r'^bin/', '', i))
            for i in init_files
        ]
        for init_template in init_templates:
            with open(init_template, "rb") as f:
                buf = f.read().decode("utf-8")
            # substitute
            buf = buf.replace("$BIN$", self.install_dir.rstrip("/"))
            buf = buf.replace("$DEFAULT$", default_paths["default"])
            # write out the new file
            target = re.sub(r'\.in$', '', init_template)
            with open(target, "wb") as f:
                f.write(buf.encode("utf-8"))

    def install_init_files(self):
        """
        Installs the init scripts or systemd unit files. When unit files
        get modified, takes care to reload daemon files.
        """
        systemd_reload = False
        for filename in [os.path.basename(i) for i in init_files]:
            if get_init_system() == "systemd":
                systemd_reload = True
                init_src = re.sub(r'\.in$', '', os.path.join(
                    default_paths['examples'],
                    'systemd',
                    filename))
                init_dir = '/etc/systemd/system'
                self.mkpath(init_dir)
                self.copy_file(init_src, init_dir)
            elif get_init_system() == "sysv":
                init_src = re.sub(r'\.in$', '', os.path.join(
                    default_paths['examples'],
                    'init.d',
                    filename))
                init_dir = default_paths['sysv']
                self.mkpath(init_dir)
                init_file = re.sub(r'\.in$', '', os.path.join(
                    init_dir,
                    filename))
                self.copy_file(init_src, init_dir)
                os.chmod(init_file, 0o0755)
        if systemd_reload:
            self.spawn(["systemctl", "daemon-reload"])

    def generate_conf_files(self):
        """
        Generates shinken configuration files from templates
        """
        conf_templates = []
        conf_base = os.path.join(default_paths['examples'], 'etc')
        for path, subdirs, files in os.walk(conf_base):
            for name in files:
                if name.endswith(".in"):
                    conf_template = os.path.join(path, name)
                    conf_templates.append(conf_template)

        # Processes template files expansion
        for conf_template in conf_templates:
            target = re.sub(r'\.in$', '', conf_template)
            update_file_with_string(
                conf_template,
                target,
                [
                    r'^modules_dir=.*',
                    r'^#user=.*',
                    r'^#group=.*',
                    r'^shinken_user=\w+',
                    r'^shinken_group=\w+',
                    r'^workdir=.+',
                    r'^lock_file=.+/([^/]+.pid)',
                    r'^local_log=.+/([^/]+.log)',
                ],
                [
                    r'modules_dir=%s' % self.modules,
                    r'user=%s' % self.user,
                    r'group=%s' % self.group,
                    r'shinken_user=%s' % self.user,
                    r'shinken_group=%s' % self.group,
                    r'workdir=%s' % self.workdir,
                    r'lock_file=%s/\1' % self.lockdir,
                    r'local_log=%s/\1' % self.logdir,
                ]
            )

    def install_conf_files(self):
        """
        Installs shinken configuration files previously generated

        Template files are ignored.
        """
        conf_files = []
        conf_base = os.path.join(default_paths['examples'], 'etc')
        for path, subdirs, files in os.walk(conf_base):
            for name in files:
                if name.endswith(".in"):
                    continue
                conf_file = os.path.join(path, name)
                conf_files.append(conf_file)

        for filename in conf_files:
            conf_file = filename.replace(conf_base, self.confdir)
            conf_dir = os.path.dirname(conf_file)
            self.mkpath(conf_dir)
            self.copy_file(filename, conf_file)

    def run(self):
        """
        Run command.
        """
        self.generate_conf_files()
        self.generate_default_files()
        self.generate_init_files()
        if self.install_conf:
            self.install_conf_files()
        if self.install_default:
            self.install_default_files()
        if self.install_init:
            self.install_init_files()
        # Enforces files and directories ownership
        for c in ['run', 'log', 'var']:
            p = default_paths[c]
            self.spawn(["chown", "-R", "%s:%s" % (self.user, self.group), p])
        for c in ['libexec']:
            p = default_paths[c]
            self.spawn(["chmod", "-R", "+X", p])


###############################################################################
#
# Setup
#
###############################################################################

# Metadata comes from pyproject.toml; only the dynamic parts are passed here.
#
# data_files are NOT passed to wheel builds. They use absolute system
# paths (/etc/shinken, /var/lib/shinken, ...), and the VIRTUAL_ENV
# branch above even redirects them into whatever venv the build runs
# in: setuptools then mangles them into site-packages and the wheel
# contents depend on the build machine. Packagers stage these files
# themselves at FHS paths (see packaging/). Source installs
# (`python setup.py install`) keep them.
if 'bdist_wheel' in sys.argv:
    data_files = []

setup(
    data_files=data_files,
    cmdclass={
        'post_install': post_install,
    },
)
