#!/usr/bin/env bash
# Run only on a disposable Linux CI runner.
set -euo pipefail
script_dir="$(cd "$(dirname "$0")" && pwd)"
source "$script_dir/images.env"
cd "$(dirname "$0")/.."
umask 077
VM_DIR=$(mktemp -d "${RUNNER_TEMP:-/tmp}/hermes-vm.XXXXXXXX")
export VM_DIR
ansible-playbook -i molecule/default/inventory.yml -e @molecule/default/fixture.yml \
  molecule/default/verify.yml --syntax-check
pid=
cleanup() {
  result=$?
  trap - EXIT
  if (( result != 0 )) && declare -F guest >/dev/null; then
    guest 'sudo docker logs --tail 80 hermes-kanban-ci' || true
  fi
  if [[ -n "$pid" ]]; then
    kill "$pid" 2>/dev/null || true
    wait "$pid" 2>/dev/null || true
  fi
  if (( result != 0 )); then
    tail -100 "$VM_DIR/serial.log" 2>/dev/null || true
  fi
  rm -rf -- "$VM_DIR"
  exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT TERM
# Images are fetched into a shared cache directory when CI provides one;
# the pristine root.img is copied out, so qemu-img resize never mutates it.
if [[ -n "${CI_IMAGE_CACHE:-}" ]]; then
  mkdir -p "$CI_IMAGE_CACHE"
  img_dir=$CI_IMAGE_CACHE
else
  img_dir=$VM_DIR
fi
fetch() {
  if [[ -s "$img_dir/$2" ]]; then
    echo "Using cached $2"
    echo "$3  $img_dir/$2" | sha256sum --check
  else
    curl --fail --location --silent --show-error --retry 4 --max-time 480 "$base/$1" -o "$img_dir/$2"
    echo "$3  $img_dir/$2" | sha256sum --check
  fi
}
fetch "$image.img" root.img "$sha_root"
fetch "unpacked/$image-vmlinuz-generic" kernel "$sha_kernel"
fetch "unpacked/$image-initrd-generic" initrd "$sha_initrd"
if [[ "$img_dir" != "$VM_DIR" ]]; then
  cp "$img_dir/root.img" "$VM_DIR/root.img"
fi
qemu-img resize -f qcow2 "$VM_DIR/root.img" 12G
ssh-keygen -q -t ed25519 -N '' -f "$VM_DIR/id_ed25519"
cat > "$VM_DIR/user-data" <<EOF
#cloud-config
users:
  - name: ubuntu
    shell: /bin/bash
    sudo: ALL=(ALL) NOPASSWD:ALL
    lock_passwd: true
    ssh_authorized_keys:
      - $(cat "$VM_DIR/id_ed25519.pub")
ssh_pwauth: false
EOF
printf 'instance-id: hermes-ci\nlocal-hostname: hermes-ci\n' > "$VM_DIR/meta-data"
cat > "$VM_DIR/network" <<'EOF'
version: 2
ethernets:
  uplink:
    match:
      macaddress: "52:54:00:12:34:56"
    dhcp4: true
EOF
cloud-localds --network-config="$VM_DIR/network" "$VM_DIR/seed.img" "$VM_DIR/user-data" "$VM_DIR/meta-data"
if [[ -c /dev/kvm && ! -w /dev/kvm ]]; then
  sudo setfacl -m "u:$(id -un):rw" /dev/kvm
fi
accel=(-accel tcg,thread=multi -cpu max)
if [[ -w /dev/kvm ]]; then accel=(-accel kvm -cpu host); fi
echo "QEMU microvm ${accel[*]}"
qemu-system-x86_64 -machine microvm,acpi=on "${accel[@]}" -m 4096 -smp 2 \
  -nodefaults -display none -no-reboot -serial "file:$VM_DIR/serial.log" \
  -kernel "$img_dir/kernel" -initrd "$img_dir/initrd" \
  -append 'console=ttyS0 root=LABEL=cloudimg-rootfs rw panic=1' \
  -drive "id=root,file=$VM_DIR/root.img,format=qcow2,if=none" -device virtio-blk-device,drive=root \
  -drive "id=seed,file=$VM_DIR/seed.img,format=raw,if=none,readonly=on" -device virtio-blk-device,drive=seed \
  -netdev user,id=net,hostfwd=tcp:127.0.0.1:22222-:22 \
  -device virtio-net-device,netdev=net,mac=52:54:00:12:34:56 &
pid=$!
guest() {
  ssh -F /dev/null -p 22222 -o BatchMode=yes -o ConnectTimeout=4 -o IdentitiesOnly=yes \
    -o StrictHostKeyChecking=accept-new -o "UserKnownHostsFile=$VM_DIR/known_hosts" \
    -i "$VM_DIR/id_ed25519" ubuntu@127.0.0.1 "$@"
}
deadline=$((SECONDS+420))
until guest true 2>/dev/null; do
  kill -0 "$pid"
  (( SECONDS < deadline )) || { echo "Guest SSH timeout"; exit 1; }
  sleep 3
done
guest 'timeout 240 cloud-init status --wait && uname -a && cat /etc/os-release'
guest 'sudo apt-get update -qq && sudo env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends docker.io docker-cli && sudo systemctl start docker'
echo "Pulling the prebuilt Hermes image inside the disposable guest"
guest 'sudo docker pull nousresearch/hermes-agent@sha256:ddd4943cdf27b97202d3d045490bc4413cddfffd7d91ba7b04f06964b977ec6f && sudo mkdir -p /opt/fixture'
tar -C .. -cf - docker/start.py profiles plugins/ticket-roles tests iac/demo.sh iac/merge_config.py | guest 'sudo tar -xf - -C /opt/fixture && sudo chmod -R a+rX /opt/fixture'
guest 'sudo docker run --rm -i --user hermes --entrypoint /bin/bash nousresearch/hermes-agent@sha256:ddd4943cdf27b97202d3d045490bc4413cddfffd7d91ba7b04f06964b977ec6f -se' <<'PROBE'
id
cat /etc/os-release
command -v hermes
hermes --version
setpriv --version
command -v cc
/opt/hermes/.venv/bin/python -c 'import yaml,ctypes; ctypes.CDLL("libseccomp.so.2")'
PROBE
molecule test -s default
