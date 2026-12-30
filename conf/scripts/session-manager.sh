#!/usr/bin/env zsh

emulate -L zsh
setopt errexit nounset pipefail

TMUX_CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/tmux"
TMUX_SESSIONS_DIR="${TMUX_CONFIG_DIR}/sessions"

die() {
  print -r -- "session-manager: $*" >&2
  exit 1
}

tmux_cmd() {
  if [[ -n "${TMUX_SOCKET:-}" ]]; then
    command tmux -L "${TMUX_SOCKET}" "$@"
  else
    command tmux "$@"
  fi
}

validate_session_name() {
  local name="${1-}"
  [[ -n "${name}" ]] || die "session name must not be empty"
  if [[ "${name}" == *:* || "${name}" == *.* ]]; then
    die "invalid session name '${name}': must not contain ':' or '.'"
  fi
}

find_recipe() {
  local name="${1-}"
  local local_recipe="${TMUX_SESSIONS_DIR}/local/${name}.sh"
  local shared_recipe="${TMUX_SESSIONS_DIR}/${name}.sh"

  if [[ -f "${local_recipe}" ]]; then
    print -r -- "${local_recipe}"
    return 0
  fi
  if [[ -f "${shared_recipe}" ]]; then
    print -r -- "${shared_recipe}"
    return 0
  fi
  return 1
}

run_recipe_fn() {
  local recipe_path="${1:?missing recipe path}"
  local fn_name="${2:?missing function name}"
  local session_name="${3:?missing session name}"
  local require_fn="${4:-0}"

  (
    source "${recipe_path}"
    if typeset -f "${fn_name}" >/dev/null 2>&1; then
      "${fn_name}" "${session_name}"
    elif [[ "${require_fn}" == "1" ]]; then
      die "recipe '${recipe_path}' is missing required function '${fn_name}'"
    fi
  )
}

normalize_env_window_styles() {
  local session_name="${1:?missing session name}"
  local wid env_tag opt
  local -a legacy_opts=(
    window-status-style
    window-status-current-style
    pane-border-style
    pane-active-border-style
    pane-border-format
    pane-border-status
  )

  while IFS= read -r wid; do
    [[ -n "${wid}" ]] || continue
    env_tag="$(tmux_cmd show-options -wqv -t "${wid}" @workspace_env 2>/dev/null || true)"
    [[ -n "${env_tag}" ]] || continue
    for opt in "${legacy_opts[@]}"; do
      tmux_cmd set-window-option -u -t "${wid}" "${opt}" 2>/dev/null || true
    done
  done < <(tmux_cmd list-windows -t "=${session_name}" -F '#{window_id}' 2>/dev/null || true)
}

apply_style_if_needed() {
  local session_name="${1:?missing session name}"
  local force="${2:-0}"
  local recipe=""
  local styled=""

  recipe="$(find_recipe "${session_name}" 2>/dev/null || true)"
  [[ -n "${recipe}" ]] || return 0

  if [[ "${force}" != "1" ]]; then
    styled="$(tmux_cmd show-options -t "=${session_name}:" -qv @workspace_styled 2>/dev/null || true)"
    [[ "${styled}" == "1" ]] && return 0
  fi

  run_recipe_fn "${recipe}" "workspace_apply_style" "${session_name}" 0
  normalize_env_window_styles "${session_name}"
  tmux_cmd set-option -t "=${session_name}:" @workspace_styled 1
}

ensure_session() {
  local session_name="${1-}"
  local recipe=""

  validate_session_name "${session_name}"

  if tmux_cmd has-session -t "=${session_name}" 2>/dev/null; then
    apply_style_if_needed "${session_name}" 0
    return 0
  fi

  recipe="$(find_recipe "${session_name}" 2>/dev/null || true)"
  if [[ -n "${recipe}" ]]; then
    run_recipe_fn "${recipe}" "workspace_create" "${session_name}" 1
    apply_style_if_needed "${session_name}" 1
  else
    tmux_cmd new-session -d -s "${session_name}"
  fi
}

attach_or_switch() {
  local session_name="${1:?missing session name}"
  local change="attach-session"
  [[ -n "${TMUX:-}" ]] && change="switch-client"
  tmux_cmd "${change}" -t "=${session_name}"
}

list_templates() {
  setopt local_options null_glob
  local -A seen
  local file base

  for file in "${TMUX_SESSIONS_DIR}/local/"*.sh; do
    base="${file:t}"
    [[ "${base}" == .* || "${base}" == *.example ]] && continue
    base="${base%.sh}"
    seen[${base}]=1
    print -r -- "${base}"$'\t'"local"$'\t'"${file}"
  done

  for file in "${TMUX_SESSIONS_DIR}/"*.sh; do
    base="${file:t}"
    [[ "${base}" == .* || "${base}" == *.example ]] && continue
    base="${base%.sh}"
    [[ -n "${seen[${base}]-}" ]] && continue
    seen[${base}]=1
    print -r -- "${base}"$'\t'"shared"$'\t'"${file}"
  done
}

cmd_candidates() {
  local -A seen_sessions
  local sess wins win_names tpl_name scope _tpl_path

  while IFS=$'\t' read -r sess wins; do
    [[ -n "${sess}" ]] || continue
    seen_sessions[${sess}]=1
    win_names="$(tmux_cmd list-windows -t "=${sess}" -F "#{window_name}" 2>/dev/null | paste -sd ',' - || true)"
    print -r -- "${sess}"$'\t'"[session]  ${sess}  (${wins}w: ${win_names})"
  done < <(tmux_cmd list-sessions -F "#{session_name}"$'\t'"#{session_windows}" 2>/dev/null || true)

  while IFS=$'\t' read -r tpl_name scope _tpl_path; do
    [[ -n "${tpl_name}" ]] || continue
    [[ -n "${seen_sessions[${tpl_name}]-}" ]] && continue
    print -r -- "${tpl_name}"$'\t'"[template] ${tpl_name}  (${scope} workspace)"
  done < <(list_templates)
}

cmd_pick() {
  local candidates selected target fzf_rc=0
  candidates="$(cmd_candidates)"
  if [[ -z "${candidates}" ]]; then
    print -r -- "No sessions or workspace templates found." >&2
    return 1
  fi

  command -v fzf >/dev/null 2>&1 || die "missing command: fzf"
  local fzf_colors
  fzf_colors="$(tmux_cmd show-option -gqv @thm_fzf_colors 2>/dev/null || true)"
  : "${fzf_colors:=bg:#151517,bg+:#2a2a2a,fg:#e0dedf,fg+:#eaf5f5,hl:#6fa3fd,hl+:#c48fff,info:#5fa9b4,prompt:#6fa3fd,pointer:#c48fff,marker:#d9ba6f,spinner:#c48fff,header:#8a8a8a,border:#4b4b4b,gutter:#151517}"
  selected="$(print -r -- "${candidates}" | fzf \
    --delimiter=$'\t' \
    --with-nth=2 \
    --select-1 \
    --exit-0 \
    --color="${fzf_colors}" \
    --border=rounded \
    --border-label=" sessions " \
    --prompt="❯ " \
    --pointer="▊" \
    --header="Enter 切换/创建工作区")" || fzf_rc=$?
  if (( fzf_rc != 0 )); then
    return 0
  fi

  target="${selected%%$'\t'*}"
  [[ -n "${target}" ]] || return 0
  ensure_session "${target}"
  attach_or_switch "${target}"
}

cmd_restyle_all() {
  local sess
  while IFS= read -r sess; do
    [[ -n "${sess}" ]] || continue
    apply_style_if_needed "${sess}" 1
  done < <(tmux_cmd list-sessions -F "#{session_name}" 2>/dev/null || true)
}

cmd_list() {
  local sess wins tpl_name scope tpl_path
  local found=0

  print -r -- "Active sessions:"
  while IFS=$'\t' read -r sess wins; do
    [[ -n "${sess}" ]] || continue
    found=1
    print -r -- "  - ${sess} (${wins} windows)"
  done < <(tmux_cmd list-sessions -F "#{session_name}"$'\t'"#{session_windows}" 2>/dev/null || true)
  (( found )) || print -r -- "  (none)"

  found=0
  print -r -- "Templates:"
  while IFS=$'\t' read -r tpl_name scope tpl_path; do
    [[ -n "${tpl_name}" ]] || continue
    found=1
    print -r -- "  - ${tpl_name} [${scope}] ${tpl_path}"
  done < <(list_templates)
  (( found )) || print -r -- "  (none)"
}

usage() {
  cat >&2 <<'EOF'
Usage: session-manager.sh <command> [args]
  ensure <name>    Idempotently create session (from recipe if present) or apply missing styles
  open <name>      Ensure session and attach-session / switch-client
  pick             Pick an active session or workspace template via fzf and open it
  candidates       Print tab-delimited picker entries (for scripting/testing)
  restyle-all      Re-apply styles for all running sessions that match a recipe
  list             List active sessions and discovered workspace templates
EOF
  exit 1
}

main() {
  local subcmd="${1-}"
  shift $(( $# > 0 ? 1 : 0 ))

  case "${subcmd}" in
    ensure)
      [[ $# -eq 1 ]] || usage
      ensure_session "$1"
      ;;
    open)
      [[ $# -eq 1 ]] || usage
      ensure_session "$1"
      attach_or_switch "$1"
      ;;
    pick)
      [[ $# -eq 0 ]] || usage
      cmd_pick
      ;;
    candidates)
      [[ $# -eq 0 ]] || usage
      cmd_candidates
      ;;
    restyle-all)
      [[ $# -eq 0 ]] || usage
      cmd_restyle_all
      ;;
    list)
      [[ $# -eq 0 ]] || usage
      cmd_list
      ;;
    *)
      usage
      ;;
  esac
}

main "$@"
