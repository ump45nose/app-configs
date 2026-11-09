#!/bin/sh
set -eu
assemble() {
  dev="$1"
  uuid="$2"
  if mdadm --detail "$dev" >/dev/null 2>&1; then
    return 0
  fi
  mdadm --assemble "$dev" --uuid="$uuid"
}
readwrite_if_needed() {
  dev="$1"
  name=${dev#/dev/}
  state=$(cat "/sys/block/${name}/md/array_state")
  case "$state" in
    readonly|read-auto) mdadm --readwrite "$dev" ;;
  esac
}
assemble /dev/md0 5d685d35-e639-03e5-8982-9dca5eb686c7
assemble /dev/md127 c0754912-7e8d-c14d-3707-2c5b9ba387ad
readwrite_if_needed /dev/md0
readwrite_if_needed /dev/md127
vgchange -ay trim_372c84f2_e513_45bc_b14a_1f9917e5c421
vgchange -ay trim_e3f0ce44_5205_4793_bbbc_1b5b12e50ca0
