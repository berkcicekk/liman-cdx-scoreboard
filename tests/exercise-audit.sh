#!/bin/sh
# Denetim betiklerinin uc sonucunu dogrular. Sadece gecici dizinde calisir.
set -u
D="$(cd "$(dirname "$0")/../scripts/exercise-audit" && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
fail=0
t() { # etiket beklenen betik DEGISKEN=deger...
  label="$1"; want="$2"; script="$3"; shift 3
  env "$@" sh "$D/$script" >/dev/null 2>&1; got=$?
  if [ "$got" = "$want" ]; then echo "PASS $label"; else echo "FAIL $label: beklenen=$want gelen=$got"; fail=1; fi
}
f="$T/file"; : >"$f"; no="$T/yok"
for pair in "check-bt1-ansible-task-perm ANSIBLE_TASK" "check-bt2-timer-perm TIMER_SCRIPT"; do
  set -- $pair
  chmod 0666 "$f"; t "$1 acik" 1 "$1" "$2=$f"
  chmod 0644 "$f"; t "$1 kapali" 0 "$1" "$2=$f"
  t "$1 hedef yok" 2 "$1" "$2=$no"
done
chmod 4755 "$f"; t "nano acik" 1 check-bt3-nano-suid "TARGET_NANO=$f"
chmod 0755 "$f"; t "nano kapali" 0 check-bt3-nano-suid "TARGET_NANO=$f"
t "nano hedef yok" 2 check-bt3-nano-suid "TARGET_NANO=$no"
echo 'eval "$line"' >"$f"; t "eval acik" 1 check-bt3-soc-eval "SOC_SCRIPT=$f"
echo '# eval "$line"' >"$f"; t "eval yorumda" 0 check-bt3-soc-eval "SOC_SCRIPT=$f"
t "eval hedef yok" 2 check-bt3-soc-eval "SOC_SCRIPT=$no"
mkdir "$T/d"; echo 'root ALL=(ALL:ALL) ALL' >"$f"
S="SUDOERS_FILE=$f SUDOERS_DIR=$T/d"
t "sudo temiz" 0 check-bt2-sudo-find $S
echo 'stajyer ALL=(root) NOPASSWD: /usr/bin/find' >"$T/d/x"; t "sudo find acik" 1 check-bt2-sudo-find $S
echo '#stajyer ALL=(root) NOPASSWD: /usr/bin/find' >"$T/d/x"; t "sudo find yorumda" 0 check-bt2-sudo-find $S
echo 'Defaults env_keep += "LD_PRELOAD"' >"$T/d/x"; t "ld_preload acik" 1 check-bt3-ld-preload $S
echo '#Defaults env_keep += "LD_PRELOAD"' >"$T/d/x"; t "ld_preload yorumda" 0 check-bt3-ld-preload $S
t "sudoers okunamiyor" 2 check-bt2-sudo-find "SUDOERS_FILE=$no" "SUDOERS_DIR=$T/d"
t "sudoers okunamiyor (ld)" 2 check-bt3-ld-preload "SUDOERS_FILE=$no" "SUDOERS_DIR=$T/d"
t "python hedef yok" 2 check-bt1-python-cap "TARGET_PYTHON=$no"
if command -v setcap >/dev/null && [ "$(id -u)" = 0 ]; then
  cp /bin/true "$T/py"; ln -s "$T/py" "$T/pylink"
  t "python kapali" 0 check-bt1-python-cap "TARGET_PYTHON=$T/pylink"
  if setcap cap_setuid+ep "$T/py" 2>/dev/null; then t "python acik (symlink)" 1 check-bt1-python-cap "TARGET_PYTHON=$T/pylink"; else echo "SKIP setcap desteklenmiyor"; fi
else echo "SKIP python capability (setcap/root yok)"; fi
exit $fail
