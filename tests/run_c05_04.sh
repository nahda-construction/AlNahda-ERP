#!/usr/bin/env bash
# Reuse the disposable upstream runners without changing their files.
set -euo pipefail
cd "$(dirname -- "${BASH_SOURCE[0]}")/.."
umask 077
[[ $EUID != 0 ]]
export DASH_DIR=$(mktemp -d /tmp/nahda-dashboard.XXXXXXXX)
trap 'rm -rf -- "$DASH_DIR"' EXIT
(
    # Upstream assignment and goods fixtures use a fixed loopback port.
    exec 9>"/tmp/nahda-c0504-$UID.lock"
    flock 9
    source <(sed -e '/^cd /d' -e '/-m tests.c08_02.browser$/d' tests/run_c08_02.sh)
    "$ERP_PYTHON" -m tests.c05_04.progress
)
(
    export DASH_LAB=1 ERP_PRINT_LOCK="$DASH_DIR/render.lock"
    source <(sed -e '/^cd /d' -e 's/tests.c07_03.settings/tests.c05_04.settings/' \
        -e 's/tests.c07_03.setup/tests.c05_04.setup/' -e 's/tests.c07_03.web/tests.c05_04.web/' \
        -e 's/tests.c07_03.browser/tests.c05_04.browser/' tests/run_c07_03.sh)
)
