# shot2ocr

<p align="center">
  <a href="assets/promo.mp4">
    <img src="assets/promo-poster.png" width="800" alt="Watch the shot2ocr promo (56s)">
  </a>
  <br>
  <sub><a href="assets/promo.mp4">watch the promo (56s)</a></sub>
</p>

Take a screenshot, transcribe it with a local vision-language model through a
llama.cpp-compatible router, and put **only the transcribed text** on the
clipboard. The screenshot is streamed into memory — it is never written to disk.
Prose is copied as plain text; math is transcribed as LaTeX.

## Install

```bash
curl -fsSL https://github.com/iSparsh/shot2ocr/releases/latest/download/install.sh | bash
```

The installer asks before downloading or installing anything. Use `-y` for
non-interactive installs. It installs into XDG directories under your home and
does not edit your shell profile or compositor config.

A Linux desktop session and a running llama-router with a vision model are
required for OCR; the installer checks and explains anything that is missing.

## Use

```bash
shot2ocr                         # region screenshot -> model -> clipboard
shot2ocr --mode full             # whole screen
shot2ocr --image path/to.png     # transcribe an existing image (testing)
shot2ocr --list-models           # list model IDs on the router
shot2ocr --no-clipboard          # print the text instead of copying it
shot2ocr doctor                  # dependency / capability report
shot2ocr docs llama-router       # setup guide URL (add --open for browser)
shot2ocr update                  # reinstall / upgrade
shot2ocr uninstall               # remove the installed tool
```

`shot2ocr --help` lists all options.

## Config

Created on first install at `~/.config/shot2ocr/config.toml` (or under
`XDG_CONFIG_HOME`). Set `base_url` to your router endpoint and `model` to a
vision model ID from `shot2ocr --list-models`. `SHOT2OCR_CONFIG` and `--config`
override the path. Updates never overwrite your config without permission.

## Docs

- [llama-router setup guide](docs/llama-router.md)
- `shot2ocr doctor` reports which screenshot backends and clipboard tools are
  available and what will not work until they are installed.
