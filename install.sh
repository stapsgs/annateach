#!/bin/bash
# AnnaTeach for Mac: installs the latest version, or updates to it. Data is never touched.
# curl -fsSL https://raw.githubusercontent.com/stapsgs/annateach/main/install.sh | bash
set -euo pipefail

main() {
  [ "$(uname)" = Darwin ] || { echo "Этот установщик только для Mac."; exit 1; }
  local kind=intel base=https://github.com/stapsgs/annateach/releases/latest/download dest tmp name app old
  [ "${ANNATEACH_BASE:-}" = http://127.0.0.1:8123 ] && base="$ANNATEACH_BASE"      # release checks on GitHub only
  [ "$(sysctl -n hw.optional.arm64 2>/dev/null || true)" = 1 ] && kind=arm64
  name="AnnaTeach-mac-$kind.zip"
  dest="${ANNATEACH_DIR:-/Applications}"
  [ -w "$dest" ] || { dest="$HOME/Applications"; mkdir -p "$dest"; }
  app="$dest/AnnaTeach.app"
  local data="$HOME/Library/Application Support/AnnaTeach"
  [ -d "$data/previous" ] && [ ! -e "$data/previous.noindex" ] && mv "$data/previous" "$data/previous.noindex"   # hidden from Spotlight
  old="$data/previous.noindex/AnnaTeach.app"
  tmp="$(mktemp -d)"; trap "rm -rf '$tmp'" EXIT

  echo "Скачиваю AnnaTeach…"
  curl -fL --progress-bar --retry 3 -o "$tmp/$name" "$base/$name"
  curl -fsSL --retry 3 -o "$tmp/SHA256SUMS.txt" "$base/SHA256SUMS.txt"
  echo "Проверяю…"
  (cd "$tmp" && grep " $name\$" SHA256SUMS.txt | shasum -a 256 -c - >/dev/null) || { echo "Файл скачался с ошибкой. Запустите команду ещё раз."; exit 1; }
  ditto -x -k "$tmp/$name" "$tmp/new"
  "$tmp/new/AnnaTeach.app/Contents/MacOS/AnnaTeach" --trial || { echo "Эта версия не запускается на вашем Mac. Ничего не изменено."; exit 1; }

  if pgrep -f "$app/Contents/MacOS/AnnaTeach" >/dev/null; then
    echo "Сохраните работу и закройте AnnaTeach. Жду…"
    while pgrep -f "$app/Contents/MacOS/AnnaTeach" >/dev/null; do sleep 1; done
  fi
  if [ -e "$app" ]; then              # the old version is kept, never deleted before the new one is in place
    mkdir -p "$(dirname "$old")"; rm -rf "$old"; mv "$app" "$old"
  fi
  if ! mv "$tmp/new/AnnaTeach.app" "$app"; then
    rm -rf "$app"
    if [ -e "$old" ]; then ditto "$old" "$app" || echo "Прежняя версия сохранена здесь: $old"; fi
    echo "Не удалось установить."; exit 1
  fi
  echo "Готово: $app"
  [ -n "${ANNATEACH_NO_START:-}" ] || open "$app"
}
main
