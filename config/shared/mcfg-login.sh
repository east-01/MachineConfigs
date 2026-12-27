# Only a terminal login; never an automation shell, file transfer or nested Bash.
if [[ $- == *i* && -t 0 && -t 1 && -z ${SSH_ORIGINAL_COMMAND:-} ]] && shopt -q login_shell; then
  "$HOME/.config/machineconfigs/bin/mcfg" --login || :
fi
