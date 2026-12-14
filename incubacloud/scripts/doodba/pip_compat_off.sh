#!/usr/bin/env bash
# A build step of the instance's image (doodba's ``odoo/custom/build.d``),
# not a host script: remove the pip.conf pip_compat_on.sh wrote for
# doodba's 700-odoo-install, and its constraints, right after that step.
# Nothing later in the image, nor what the instance installs with pip,
# reads them.
#
# Usage: pip_compat_off.sh   (run by doodba's build, as root, no arguments)
#
# A pip.conf that is not ours (its first line is not pip_compat_on.sh's)
# stays.
#
# IC_PIP_CONF and IC_PIP_CONSTRAINTS override the paths, for the tests.
set -euo pipefail

conf="${IC_PIP_CONF:-/etc/pip.conf}"
constraints="${IC_PIP_CONSTRAINTS:-/etc/incubacloud-pip-constraints.txt}"
marker="# incubacloud: 690-incubacloud-pip-compat-on, removed by 710"

rm -f "$constraints"
if [ -f "$conf" ] && [ "$(head -n 1 "$conf")" = "$marker" ]; then
    rm -f "$conf"
    echo "[incubacloud] pip's default editable mode again"
fi
