# Return a GRUB menu path for a kernel *and its initramfs*.
# Use IDs when available. Alpine GRUB can also generate title-only entries.
function key(line, parts, total, id) {
    total = split(line, parts, "'")
    if (total < 3) return ""
    id = parts[2]
    if (line ~ /menuentry_id_option|--id / && total >= 5) id = parts[total-1]
    if (id ~ /[<>$\\;`]/) return ""
    return id
}
$1 == "submenu" { parent=key($0); next }
$1 == "menuentry" {
    entry=key($0)
    if (parent != "" && entry != "") entry = parent ">" entry
    kernel=0
    next
}
$1 ~ /^(linux|linuxefi|linux16)$/ {
    n=split($2, a, "/")
    kernel=(a[n] == "vmlinuz-" want && $0 !~ / recovery( |$)/)
}
$1 ~ /^(initrd|initrdefi|initrd16)$/ && kernel && entry != "" {
    for (i=2; i<=NF; i++) {
        n=split($i, a, "/")
        if (a[n] == "initrd.img-" want || a[n] == "initramfs-" want) {
            if (entry ~ />/) { print entry; matched=1; exit }
            if (!simple) simple=entry
        }
    }
}
/^}/ { parent="" }
END {
    if (!matched && simple) print simple
    if (!matched && !simple) exit 1
}
