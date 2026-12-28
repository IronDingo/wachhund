#!/bin/sh
# Sets Wachhund up, or repairs it; run it as often as you like.
#   sh setup.sh            everything, then the first start: the Telegram bot, the camera, your phone
#   sh setup.sh files      only the model and the Python packages
#   sh setup.sh service    only the command, the service and the live page
#   sh setup.sh proton     only Proton's tool for the backup (64-bit Intel and AMD)
# It never asks for a password: what has to be installed first, it only names.
set -eu
cd "$(dirname "$0")"
login=$PATH
PATH="$PATH:$HOME/.local/bin"           # a new uv may be there, where the shell looks only after the next login

have() { command -v "$1" > /dev/null 2>&1; }

check() {       # is everything there? If not: the exact command
    need=
    { have ffmpeg && ffmpeg -hide_banner -encoders 2> /dev/null | grep -q libx264; } || need=' ffmpeg'
    have curl || need="$need curl"
    have uv || need="$need uv"
    [ -n "$need" ] || return 0
    # shellcheck disable=SC1090
    system=$( (. "${OS_RELEASE:-/etc/os-release}" && echo " $ID ${ID_LIKE:-} ") 2> /dev/null || true)
    echo "Still missing:$need. Install it, then run this again:"
    case $system in
    *' arch '*)
        echo "  sudo pacman -S --needed$need" ;;
    *' debian '*|*' ubuntu '*)
        echo "  sudo apt install$(echo "$need" | sed 's/ uv/ pipx/')"
        have uv || echo '  pipx install uv' ;;
    *' rhel '*|*' centos '*|'')
        others ;;
    *' fedora '*)                       # its own ffmpeg can't write H.264 the way the clips need it
        # shellcheck disable=SC2016
        [ "${need#* ffmpeg}" = "$need" ] || echo '  sudo dnf install' \
            'https://mirrors.rpmfusion.org/free/fedora/rpmfusion-free-release-$(rpm -E %fedora).noarch.rpm'
        echo "  sudo dnf install --allowerasing$need" ;;
    *)
        others ;;
    esac
    exit 1
}

others() {
    echo '  ffmpeg (with the x264 encoder) and curl from your distribution,'
    echo '  uv from https://docs.astral.sh/uv/getting-started/installation/'
}

fetch() {       # address, file, SHA-256: a download that isn't exactly this file is thrown away
    echo "$3  $2" | sha256sum --check --status 2> /dev/null && return
    mkdir -p "$(dirname "$2")"
    curl -#fL --connect-timeout 10 --speed-limit 1000 --speed-time 30 --retry 3 -o "$2.part" "$1" || offline "$2"
    echo "$3  $2.part" | sha256sum --check --quiet || { rm "$2.part"; echo "$2 is not what it should be" >&2; exit 1; }
    mv "$2.part" "$2"
}

offline() {     # what could not be fetched
    echo "$1 could not be fetched; the reason is above. If this laptop is offline, connect it and run this again." >&2
    exit 1
}

files() {
    fetch https://huggingface.co/onnx-community/dfine_s_coco-ONNX/resolve/a3cf03147a9b86c78475139115c8ac142577352d/onnx/model.onnx \
          models/dfine_s.onnx cd8a49a945feda6d28c6304ae8ae85c2759ba1d78a5a83a22c5ce8db82ef7238
    [ ! -e bin/proton-drive ] || proton
    chmod 755 bin/wachhund
    # Fedora's uv would not fetch the right Python by itself
    UV_PYTHON_DOWNLOADS=automatic uv sync --frozen || offline 'What the program needs from Python'
}

proton() {
    [ "$(uname -m)" = x86_64 ] || { echo "Proton's tool works here only on 64-bit Intel and AMD" >&2; exit 1; }
    fetch https://proton.me/download/drive/cli/0.9.0/linux-x64/proton-drive \
          bin/proton-drive 4f66f984b6361084d46567b8f4fd4851f4271eb9f77e5d181e1eff3c8a332501
    chmod 755 bin/proton-drive
}

token() { grep -qs '^[^#]*TELEGRAM_CHAT *= *.' ~/.config/wachhund/telegram.env ~/.config/telegram/credentials.env; }

service() {     # one that runs already is left alone: it may be on guard
    there=$(readlink -f ~/.local/bin/wachhund || true)
    if [ -e "$there" ] && [ "$there" != "$(pwd -P)/bin/wachhund" ]; then
        echo "Another Wachhund is set up on this laptop: ${there%/bin/wachhund}"
        echo 'To use this one instead: systemctl --user disable --now wachhund; rm ~/.local/bin/wachhund'
        exit 1
    fi
    mkdir -p recordings state ~/.local/bin
    chmod 700 . recordings state
    ln -sfn "$PWD/bin/wachhund" ~/.local/bin/wachhund
    case ":$login:" in
    *":$HOME/.local/bin:"*) ;;
    *)  echo "Your shell doesn't look into ~/.local/bin (yet: often it does after the next login). Until then, type"
        echo "$PWD/bin/wachhund instead of wachhund." ;;
    esac
    if ! systemctl --user show-environment > /dev/null 2>&1; then
        echo "There is no systemd for your user here, so it can't start by itself. By hand: $PWD/bin/wachhund run"
        return
    fi
    ! systemctl --user is-active --quiet wachhund.service ||
        echo 'It runs already. After an update: systemctl --user restart wachhund (armed stays armed)'
    systemctl --user enable --force --now "$PWD/wachhund.service"
    # without this it would end with the desktop, also when that crashes
    loginctl enable-linger "$(id -un)" || echo 'It stops when you log out.'
    case " $(id -Gn) " in               # the camera belongs to whoever sits at the screen, and to this group
    *' video '*) ;;
    *)  echo 'While nobody is logged in (after a restart, or a crash of the desktop) it may not open the camera.'
        echo "To allow it: sudo usermod -aG video $(id -un), then restart the laptop." ;;
    esac
    if have tailscale && tailscale status > /dev/null 2>&1; then
        port=$(sed -n 's/^port *= *\([0-9]*\).*/\1/p' config.toml)
        tailscale serve --bg --https=8443 "http://127.0.0.1:$port" || echo 'No live page yet; the rest works.'
    fi
    bin/wachhund status
}

[ "$(id -u)" != 0 ] || { echo 'Run this as yourself, not as root.' >&2; exit 1; }
case ${1:-} in
files)      check; files ;;
service)    service ;;
proton)     proton ;;
'')         check; files
            if token; then service; else exec bin/wachhund setup; fi ;;
*)          sed -n '2,7s/^# *//p' "$0" >&2; exit 2 ;;
esac
