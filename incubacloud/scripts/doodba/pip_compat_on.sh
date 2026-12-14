#!/usr/bin/env bash
# A build step of the instance's image (doodba's ``odoo/custom/build.d``),
# not a host script: make doodba's 700-odoo-install, the step after it,
# install Odoo in setuptools' ``compat`` editable mode. pip_compat_off.sh,
# the step right after doodba's, takes the mode away again.
#
# Usage: pip_compat_on.sh   (run by doodba's build, as root, no arguments)
#
# 700-odoo-install runs ``pip install --editable`` on Odoo's tree. In
# setuptools' default mode the editable wheel maps every package of the
# tree, and building it took 38 s on 2 vCPU of Hetzner's cpx22, 37 s on
# OVH's b3-8 and 94 s on OVH's d2-4. In ``compat`` mode it only puts the
# tree's root on sys.path, as ``setup.py develop`` did: 6.7, 6.4 and
# 22 s (measured 14-dec-2026). pip reads the mode from a pip.conf, written
# here for that one step.
#
# setuptools calls the mode transitional, so the setuptools pip builds
# with is held below the major after the one this was tried on (84): a
# release that changes or drops the mode does not reach a build unseen.
# The constraint, in the same pip.conf, reaches the environment pip
# builds in, whose own pip reads that file too. Since pip 26.2 that
# environment ignores ``constraint`` and only applies ``build-constraint``,
# so the file is named under both keys; pip 25.0 accepts the second one.
#
# A pip.conf already there is not ours to rewrite: it is left, and Odoo
# installs in the default mode.
#
# IC_PIP_CONF and IC_PIP_CONSTRAINTS override the paths, for the tests.
set -euo pipefail

conf="${IC_PIP_CONF:-/etc/pip.conf}"
constraints="${IC_PIP_CONSTRAINTS:-/etc/incubacloud-pip-constraints.txt}"
# pip_compat_off.sh removes a pip.conf whose first line is this one.
marker="# incubacloud: 690-incubacloud-pip-compat-on, removed by 710"

if [ -e "$conf" ]; then
    echo "[incubacloud] $conf is already there: Odoo installs in pip's default editable mode"
    exit 0
fi
printf 'setuptools<85\n' > "$constraints"
cat > "$conf" <<EOF
$marker
[install]
config-settings = editable_mode=compat
constraint = $constraints
build-constraint = $constraints
EOF
echo "[incubacloud] Odoo installs in setuptools' compat editable mode"
