#!/bin/sh
# Sets Wachhund up, or repairs it: the model, Proton's tool, the Python packages, then service, command and live page.
# "sh setup.sh files" stops before the last three.
set -eu
cd "$(dirname "$0")"

fetch() {       # address, file, SHA-256: a download that isn't exactly this file is thrown away
    echo "$3  $2" | sha256sum --check --status 2>/dev/null && return
    mkdir -p "$(dirname "$2")"
    curl -fL --retry 3 -o "$2.part" "$1"
    echo "$3  $2.part" | sha256sum --check --quiet || { rm "$2.part"; echo "$2 is not what it should be" >&2; exit 1; }
    mv "$2.part" "$2"
}
fetch https://huggingface.co/onnx-community/dfine_s_coco-ONNX/resolve/a3cf03147a9b86c78475139115c8ac142577352d/onnx/model.onnx \
      models/dfine_s.onnx cd8a49a945feda6d28c6304ae8ae85c2759ba1d78a5a83a22c5ce8db82ef7238
fetch https://proton.me/download/drive/cli/0.9.0/linux-x64/proton-drive \
      bin/proton-drive 4f66f984b6361084d46567b8f4fd4851f4271eb9f77e5d181e1eff3c8a332501
chmod 755 bin/proton-drive bin/wachhund
uv sync --frozen
[ "${1:-}" = files ] && exit

mkdir -p recordings state ~/.local/bin
chmod 700 . recordings state
ln -sfn "$PWD/bin/wachhund" ~/.local/bin/wachhund
systemctl --user enable --now "$PWD/wachhund.service"
tailscale serve --bg --https=8443 http://127.0.0.1:8790
sleep 3
wachhund status
