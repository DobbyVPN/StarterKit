#!/bin/zsh -f
set -eu
cd "${0:A:h}"
export PATH="/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin:$PATH"
pw_packages=("$HOME"/.nvm/versions/node/*/lib/node_modules/@playwright/cli/node_modules/playwright/package.json(N))
if (( ${#pw_packages} )); then
  export NODE_PATH="${pw_packages[-1]:h:h}"
  export PATH="${NODE_PATH:h:h:h:h:h}/bin:$PATH"
else
  export NODE_PATH="$(npm root -g)/@playwright/cli/node_modules"
fi
shells=("$HOME"/Library/Caches/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-mac-*/chrome-headless-shell(N))
if (( ${#shells} )); then
  export LOCAL_CHROMIUM="${shells[-1]}"
fi
echo "Локальная проверка. Вход в Мой налог не нужен. Реальные чеки отключены."
exec node run.cjs
