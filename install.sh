#!/usr/bin/env bash
# shot2ocr installer. Run from a clone (./install.sh) or:
#   curl -fsSL https://github.com/iSparsh/shot2ocr/releases/latest/download/install.sh | bash
# Nothing is downloaded or installed until you confirm (unless -y / --yes).
set -euo pipefail

REPO="iSparsh/shot2ocr"
VERSION="${SHOT2OCR_VERSION:-latest}"
if [[ "$VERSION" == "latest" ]]; then
  RAW="${SHOT2OCR_RAW_URL:-https://github.com/${REPO}/releases/latest/download}"
else
  RAW="${SHOT2OCR_RAW_URL:-https://github.com/${REPO}/releases/download/${VERSION}}"
fi
DOC_URL="${SHOT2OCR_DOC_URL:-https://github.com/${REPO}/blob/main/docs/llama-router.md}"
UPDATE_URL="${SHOT2OCR_UPDATE_URL:-https://github.com/${REPO}/releases/latest/download/install.sh}"

DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/shot2ocr"
CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/shot2ocr"
CONFIG_FILE="${CONFIG_DIR}/config.toml"
BIN_DIR="${SHOT2OCR_BIN_DIR:-$HOME/.local/bin}"
WRAPPER="${BIN_DIR}/shot2ocr"

ASSETS=(install.sh shot2ocr.py config.toml)
DOC_ASSET="llama-router.md"

YES=0
MODE=install
MIGRATION_SKIPPED=0

if [[ -n "${NO_COLOR:-}" || "${TERM:-}" == "dumb" ]]; then
  COLOR=0
elif [[ -n "${FORCE_COLOR:-}" || -t 1 || -t 2 ]]; then
  COLOR=1
else
  COLOR=0
fi

paint() {
  local code="$1"; shift
  if (( COLOR )); then printf '\033[%sm%s\033[0m' "$code" "$*"; else printf '%s' "$*"; fi
}

say() { printf '%s\n' "$*"; }
header() { printf '%s\n' "$(paint '1;36' "$*")"; }
note() { printf '%s\n' "$(paint 33 "$*")"; }
good() { printf '%s\n' "$(paint 32 "$*")"; }
fail() { printf 'shot2ocr installer: %s\n' "$(paint 31 "$*")" >&2; exit 1; }

confirm() {
  (( YES )) && return 0
  local reply=""
  if { exec 3<>/dev/tty; } 2>/dev/null; then
    printf '\n%s [y/N] ' "$(paint '1;33' "$1")" >&3
    IFS= read -r reply <&3 || true
    exec 3<&-
  elif [[ -t 0 ]]; then
    printf '\n%s [y/N] ' "$(paint '1;33' "$1")"
    IFS= read -r reply || true
  else
    printf 'shot2ocr installer: no terminal to confirm on; re-run with -y to accept.\n' >&2
    exit 1
  fi
  [[ "$reply" =~ ^[Yy] ]] || { note "Aborted."; exit 1; }
}

fetch() {
  curl -fsSL --retry 2 --connect-timeout 10 "$1" -o "$2" || fail "download failed: $1"
}

usage() {
  cat <<'USAGE'
shot2ocr installer

Usage: install.sh [options]

  -y, --yes       Skip confirmation prompts for downloads/installs.
                  Never authorizes rewriting your config file.
  --update        Reinstall/upgrade (same as a normal install).
  --uninstall     Remove the installed wrapper and data directory.
  --report        Print install paths, environment detection and router status.
  -h, --help      Show this help.

Environment:
  SHOT2OCR_VERSION    Pin to a release tag, e.g. v0.1.0 (default: latest).
  XDG_DATA_HOME       Data directory base (default: ~/.local/share).
  XDG_CONFIG_HOME     Config directory base (default: ~/.config).
  SHOT2OCR_BIN_DIR    Wrapper directory (default: ~/.local/bin).
USAGE
}

detect_env() {
  local desktop="${XDG_CURRENT_DESKTOP:-}" name="unknown" command_line=""
  if [[ -n "${NIRI_SOCKET:-}" || "$desktop" == *niri* ]]; then
    name="niri"
    command_line="Mod+Ctrl+Print repeat=false hotkey-overlay-title=\"OCR: screenshot to clipboard\" { spawn \"${WRAPPER}\"; }"
    header "niri detected"
    say "Add to ~/.config/niri/dms/binds.kdl (or your niri config):"
    say "    $(paint 32 "${command_line}")"
  elif [[ -n "${HYPRLAND_INSTANCE_SIGNATURE:-}" || "$desktop" == *Hyprland* ]]; then
    name="Hyprland"
    header "Hyprland detected"
    say "Add to ~/.config/hypr/hyprland.conf:"
    say "    $(paint 32 "bind = \$mainMod, Print, exec, ${WRAPPER}")"
  elif [[ -n "${SWAYSOCK:-}" || -n "${I3SOCK:-}" || "$desktop" == *sway* || "$desktop" == *i3* ]]; then
    name="sway/i3"
    header "sway/i3 detected"
    say "Add to ~/.config/sway/config (or ~/.i3/config):"
    say "    $(paint 32 "bindsym \$mod+Print exec ${WRAPPER}")"
  elif [[ "$desktop" == *KDE* || "$desktop" == *Plasma* ]]; then
    name="KDE Plasma"
    header "KDE Plasma detected"
    say "KDE uses Global Shortcuts, not a config file we can safely edit."
    say "Open System Settings -> Keyboard -> Shortcuts -> Add Command / Script,"
    say "set the trigger to your preferred Print combination and the command to:"
    say "    $(paint 32 "${WRAPPER}")"
  elif [[ "$desktop" == *GNOME* ]]; then
    name="GNOME"
    header "GNOME detected"
    say "GNOME uses its own shortcut settings."
    say "Open Settings -> Keyboard -> Keyboard Shortcuts -> Add Shortcut and set"
    say "the command to:"
    say "    $(paint 32 "${WRAPPER}")"
  else
    name="generic / unrecognized"
    header "Session not recognized"
    note "No supported global-shortcut provider was detected for '${desktop:-unknown}'."
    say "Bind this command using your compositor's config or a helper such as sxhkd:"
    say "    $(paint 32 "${WRAPPER}")"
  fi
  say "$(paint 2 '(This installer did not modify any config or shortcut file.)')"
}

router_probe() {
  local base_url="http://127.0.0.1:9931/v1"
  if [[ -f "$CONFIG_FILE" ]]; then
    local parsed
    parsed="$(sed -n 's/^[[:space:]]*base_url[[:space:]]*=[[:space:]]*"\([^"]*\)".*/\1/p' "$CONFIG_FILE" | head -n 1 || true)"
    [[ -n "$parsed" ]] && base_url="$parsed"
  fi
  local endpoint="${base_url%/}/models"
  if command -v curl >/dev/null 2>&1 && curl -fsS --max-time 3 "$endpoint" >/dev/null 2>&1; then
    good "llama-router endpoint ${endpoint}: reachable"
  else
    note "llama-router endpoint ${endpoint}: NOT reachable"
    note "OCR will not work until a llama.cpp-compatible server with a vision model is running."
    say "Setup guide: $(paint 36 "${DOC_URL}")"
    say "Read it with: ${WRAPPER} docs llama-router"
  fi
}

report() {
  header "shot2ocr install summary"
  say "  wrapper: $(paint 36 "${WRAPPER}")"
  say "  data:    ${DATA_DIR}"
  say "  config:  ${CONFIG_FILE}"
  say ""
  say "Detected session: $(paint 1 "${XDG_CURRENT_DESKTOP:-unknown}") (see below)"
  detect_env
  say ""
  router_probe
}

do_uninstall() {
  header "shot2ocr uninstall"
  rm -f "$WRAPPER"
  rm -rf "$DATA_DIR"
  good "Removed ${WRAPPER} and ${DATA_DIR}"
  if [[ -f "$CONFIG_FILE" ]]; then
    say "Kept your config at ${CONFIG_FILE}"
    say "Remove it with: rm -f '${CONFIG_FILE}'"
  fi
  note "Remember to remove any keybinding you added for shot2ocr."
}

write_wrapper() {
  local qdata qurl
  printf -v qdata '%q' "$DATA_DIR"
  printf -v qurl '%q' "$UPDATE_URL"
  cat > "$WRAPPER" <<EOF
#!/usr/bin/env bash
set -euo pipefail
err() {
  if [[ -n "\${FORCE_COLOR:-}" || ( -z "\${NO_COLOR:-}" && -t 2 ) ]]; then
    printf '\033[31mshot2ocr: %s\033[0m\n' "\$*" >&2
  else
    printf 'shot2ocr: %s\n' "\$*" >&2
  fi
}
data_dir=${qdata}
install_url=${qurl}
export PATH="\$HOME/.local/bin:\$PATH"
[[ -f "\$data_dir/env.sh" ]] && source "\$data_dir/env.sh"
case "\${1-}" in
  update)
    shift
    tmp="\$(mktemp -d)"; trap 'rm -rf "\$tmp"' EXIT
    curl -fsSL "\$install_url" -o "\$tmp/install.sh" || { err "could not download installer"; exit 1; }
    exec bash "\$tmp/install.sh" --update "\$@"
    ;;
  uninstall)
    shift
    exec bash "\$data_dir/installer.sh" --uninstall "\$@"
    ;;
  help)
    exec uv run --python 3.11 "\$data_dir/shot2ocr.py" --help
    ;;
  *)
    exec uv run --python 3.11 "\$data_dir/shot2ocr.py" "\$@"
    ;;
esac
EOF
  chmod +x "$WRAPPER"
}

do_install() {
  command -v curl >/dev/null 2>&1 || fail "curl is required (install curl and retry)"
  command -v sha256sum >/dev/null 2>&1 || fail "sha256sum is required (coreutils) to verify downloads"
  [[ "$(uname -s)" == "Linux" ]] || note "Warning: shot2ocr targets Linux desktop sessions."

  INSTALL_TMP="$(mktemp -d)"
  trap 'rm -rf "${INSTALL_TMP:-}"' EXIT

  header "shot2ocr installer"
  say "Source: $(paint 36 "${RAW}/") (version: ${VERSION})"
  header "This will:"
  say "  - download and verify:"
  local asset
  for asset in "${ASSETS[@]}" "${DOC_ASSET}" SHA256SUMS; do say "      ${asset}"; done
  say "  - install files in ${DATA_DIR}"
  say "  - create ${WRAPPER}"
  if [[ ! -f "$CONFIG_FILE" ]]; then
    say "  - create ${CONFIG_FILE} from the defaults"
  else
    say "  - keep your existing ${CONFIG_FILE}"
  fi
  if ! command -v uv >/dev/null 2>&1; then
    say "  - install uv via Astral's official installer (https://astral.sh/uv/install.sh)"
  fi
  say "$(paint 2 'It will NOT edit your PATH, shell profile or compositor config.')"
  confirm "Proceed with the download and install?"

  for asset in "${ASSETS[@]}"; do
    fetch "${RAW}/${asset}" "${INSTALL_TMP}/${asset}"
  done
  fetch "${RAW}/SHA256SUMS" "${INSTALL_TMP}/SHA256SUMS"
  mkdir -p "${INSTALL_TMP}/docs"
  fetch "${RAW}/${DOC_ASSET}" "${INSTALL_TMP}/docs/${DOC_ASSET}"
  ( cd "${INSTALL_TMP}" && sha256sum -c SHA256SUMS ) || fail "checksum verification failed; nothing was installed"

  if ! command -v uv >/dev/null 2>&1; then
    say "$(paint 36 'Installing uv...')"
    fetch "https://astral.sh/uv/install.sh" "${INSTALL_TMP}/uv-install.sh"
    sh "${INSTALL_TMP}/uv-install.sh" || fail "uv install failed; see https://docs.astral.sh/uv/"
    export PATH="$HOME/.local/bin:$PATH"
    command -v uv >/dev/null 2>&1 || fail "uv was installed but is not on PATH; add $HOME/.local/bin to PATH"
  fi

  if [[ -f "$CONFIG_FILE" ]] && uv run --python 3.11 "${INSTALL_TMP}/shot2ocr.py" --config "$CONFIG_FILE" --migration-check >/dev/null 2>&1; then
    note "Your config has a pending behavior change."
    if (( YES )); then
      note "Skipping config migration (--yes never rewrites user config)."
      MIGRATION_SKIPPED=1
    elif confirm "Show the proposed change and apply it? A .bak backup will be kept."; then
      uv run --python 3.11 "${INSTALL_TMP}/shot2ocr.py" --config "$CONFIG_FILE" --migration-apply \
        || fail "config migration failed"
    else
      note "Left your config untouched."
      MIGRATION_SKIPPED=1
    fi
  fi

  mkdir -p "$DATA_DIR/docs" "$BIN_DIR" "$(dirname "$CONFIG_FILE")"
  cp "${INSTALL_TMP}/shot2ocr.py" "${DATA_DIR}/shot2ocr.py"
  cp "${INSTALL_TMP}/config.toml" "${DATA_DIR}/config.toml"
  cp "${INSTALL_TMP}/docs/llama-router.md" "${DATA_DIR}/docs/llama-router.md"
  cp "${INSTALL_TMP}/SHA256SUMS" "${DATA_DIR}/SHA256SUMS"
  cp "${INSTALL_TMP}/install.sh" "${DATA_DIR}/installer.sh"
  chmod +x "${DATA_DIR}/shot2ocr.py"

  {
    printf 'export SHOT2OCR_DATA_DIR=%q\n' "$DATA_DIR"
    printf 'export SHOT2OCR_DOC_URL=%q\n' "$DOC_URL"
    printf 'export SHOT2OCR_WRAPPER=%q\n' "$WRAPPER"
  } > "${DATA_DIR}/env.sh"

  if [[ ! -f "$CONFIG_FILE" ]]; then
    cp "${INSTALL_TMP}/config.toml" "$CONFIG_FILE"
    good "Created ${CONFIG_FILE}"
  fi

  write_wrapper

  case ":${PATH}:" in
    *":${BIN_DIR}:"*) ;;
    *) note "NOTE: ${BIN_DIR} is not on PATH. Add it with: export PATH=\"${BIN_DIR}:\$PATH\"" ;;
  esac

  if (( MIGRATION_SKIPPED )); then
    note "Config behavior changed: your config was left untouched. Run 'shot2ocr doctor' for details."
  fi

  say ""
  good "Installed shot2ocr."
  report
}

for arg in "$@"; do
  case "$arg" in
    -y|--yes) YES=1 ;;
    --update) MODE=install ;;
    --uninstall) MODE=uninstall ;;
    --report) MODE=report ;;
    -h|--help) usage; exit 0 ;;
    *) fail "unknown option: $arg (try --help)" ;;
  esac
done

case "$MODE" in
  install) do_install ;;
  uninstall) do_uninstall ;;
  report) report ;;
esac
