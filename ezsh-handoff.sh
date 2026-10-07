function handoff() {
  local script="$HOME/.ezsh/functions/agents/handoff"
  if [[ ! -f "$script" ]]; then
    print -u2 -- "handoff: launcher not found at $script"
    return 127
  fi
  local target="$(readlink "$script")"
  [[ "$target" == /* ]] || target="${script:h}/$target"
  python3 "${target:h}/handoff.py" "$@"
}
