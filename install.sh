#!/bin/bash
# Installs the `ue` shim into ~/bin and the skill doc into ~/.claude/skills/unreal
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
mkdir -p ~/bin ~/.claude/skills/unreal
printf '#!/bin/bash\nexec python "%s/ue.py" "$@"\n' "$HERE" > ~/bin/ue
chmod +x ~/bin/ue
cp "$HERE/skill/SKILL.md" ~/.claude/skills/unreal/SKILL.md
# optional git-ignored notes about your own project
[ ! -f "$HERE/skill/local.md" ] || { echo; cat "$HERE/skill/local.md"; } >> ~/.claude/skills/unreal/SKILL.md
echo "installed: ~/bin/ue and ~/.claude/skills/unreal"
