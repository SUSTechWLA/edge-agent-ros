#!/bin/sh
set -eu
exec sh "$(dirname "$(readlink -f "$0")")/start.sh" --rollback
