#!/usr/bin/env bash
# Same as: bash tools/tune-model.sh vision
exec bash "$(dirname "$0")/tune-model.sh" vision "$@"
