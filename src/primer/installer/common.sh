# primer installer library (distribution-neutral).
#
# The server prepends PRIMER_* variables and appends a distro file that
# defines distro_install(). Nothing in here touches a disk; the only
# destructive code runs in distro_install(), which primer_main() calls only
# after the server has accepted the identity verification.

set -Eeuo pipefail

log() { printf '\e[1;36mprimer:\e[0m %s\n' "$*" >&2; }

# primer_post ACTION [key=value...] -> prints the server's reply.
primer_post() {
    local action=$1 kv
    shift
    local args=()
    for kv in "$@"; do args+=(--data-urlencode "$kv"); done
    curl --silent --show-error --fail-with-body --max-time 60 --retry 5 --retry-connrefused \
        "${args[@]}" -X POST "$PRIMER_URL/api/$PRIMER_TOKEN/$action"
}

report() {
    log "$*"
    primer_post progress "message=$*" >/dev/null 2>&1 || true
}

die() {
    trap - ERR INT TERM
    log "INSTALLATION FAILED: $*"
    primer_post failed "reason=$*" >/dev/null 2>&1 || true
    log "The installation authorization has been revoked; nothing will be retried."
    log "Fix the cause, then authorize a new attempt with: primer arm $PRIMER_MACHINE"
    exit 1
}

trap 'die "command failed (line $LINENO): $BASH_COMMAND"' ERR
trap 'die "interrupted"' INT TERM

# Read identity from the running kernel, independently of firmware/iPXE.
primer_identity() {
    local f macs=()
    [[ -r /sys/class/dmi/id/product_uuid ]] || die "cannot read SMBIOS UUID from /sys/class/dmi/id/product_uuid"
    LOCAL_UUID=$(tr '[:upper:]' '[:lower:]' </sys/class/dmi/id/product_uuid)
    [[ $LOCAL_UUID == "$PRIMER_UUID" ]] || die "this machine's UUID is $LOCAL_UUID, expected $PRIMER_UUID"
    for f in /sys/class/net/*/address; do
        [[ $f == /sys/class/net/lo/address ]] && continue
        macs+=("$(<"$f")")
    done
    LOCAL_MACS=$(IFS=,; echo "${macs[*]}")
}

# Resolve the configured disk to exactly one unmounted whole disk.
primer_resolve_disk() {
    local dev candidates
    udevadm settle
    if [[ $PRIMER_DISK == auto ]]; then
        mapfile -t candidates < <(lsblk --nodeps --noheadings --paths --raw --output NAME,TYPE,RM,RO |
            awk '$2 == "disk" && $3 == "0" && $4 == "0" && $1 !~ /^\/dev\/(loop|zram|ram|sr)/ { print $1 }')
        (( ${#candidates[@]} == 1 )) ||
            die "disk = \"auto\" requires exactly one internal disk, found ${#candidates[@]}: ${candidates[*]:-none}; set a /dev/disk/by-id/ path in the configuration"
        dev=${candidates[0]}
    else
        [[ -b $PRIMER_DISK ]] || die "configured disk $PRIMER_DISK does not exist on this machine"
        dev=$(readlink -f -- "$PRIMER_DISK")
    fi
    [[ $(lsblk --nodeps --noheadings --output TYPE "$dev") == disk ]] || die "$dev is not a whole disk"
    if lsblk --noheadings --raw --output MOUNTPOINTS "$dev" | grep -q .; then
        die "$dev (or a partition on it) is mounted or used as swap; the disk is left unchanged"
    fi
    TARGET_DISK=$dev
    DISK_INFO=$(lsblk --nodeps --noheadings --output SIZE,MODEL,SERIAL "$dev" | tr -s ' ' | sed 's/^ //')
}

# Ask the server to confirm identity; this is the one-way gate to storage changes.
primer_verify() {
    local reply
    reply=$(primer_post verify "uuid=$LOCAL_UUID" "macs=$LOCAL_MACS" "disk=$TARGET_DISK ($DISK_INFO)") ||
        die "server refused identity verification: $reply"
    [[ $reply == "VERIFIED $PRIMER_MACHINE $PRIMER_UUID" ]] || die "unexpected verification reply: $reply"
}

primer_main() {
    log "provisioning $PRIMER_MACHINE ($PRIMER_UUID) from $PRIMER_URL"
    primer_identity
    primer_resolve_disk
    primer_verify
    log "identity verified; ALL DATA ON $TARGET_DISK ($DISK_INFO) WILL BE ERASED in 10 seconds (Ctrl-C aborts)"
    sleep 10
    report "installing to $TARGET_DISK ($DISK_INFO)"
    distro_install "$TARGET_DISK"
    local reply
    if ! reply=$(primer_post complete); then
        trap - ERR
        log "installation finished but the server did not record it ($reply)."
        log "Not rebooting, so this machine cannot loop back into the installer."
        primer_post failed "reason=completion not acknowledged" >/dev/null 2>&1 || true
        exit 1
    fi
    log "$reply; rebooting into the installed system"
    sleep 3
    systemctl reboot
}
