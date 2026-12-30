#--------------------------------------------------------------#
##          Theme                                             ##
#--------------------------------------------------------------#

# UI icon mode: 1 = Nerd Font + Unicode, 0 = pure Unicode/ASCII fallback (SSH-safe)
set -g @ui_icons "1"

# Core Palette — 1:1 with iTerm2 Default Dark & Neovim onedarkpro
set -g @thm_bg         "#1a1a1a"
set -g @thm_bg_float   "#151517"
set -g @thm_surface    "#2a2a2a"
set -g @thm_surface_hi "#363636"
set -g @thm_border     "#333333"
set -g @thm_muted      "#4b4b4b"
set -g @thm_subtext    "#8a8a8a"
set -g @thm_fg         "#e0dedf"
set -g @thm_fg_bright  "#eaf5f5"

# Muted onedarkpro Accents
set -g @thm_blue       "#6fa3fd"
set -g @thm_purple     "#c48fff"
set -g @thm_cyan       "#5fa9b4"
set -g @thm_green      "#4fa281"
set -g @thm_yellow     "#d9ba6f"
set -g @thm_orange     "#d9b078"
set -g @thm_red_soft   "#a9473e"

# High-Contrast Operational Guardrails (PROD / TEST / SYNC)
set -g @thm_prod       "#e01b45"
set -g @thm_prod_bg    "#3a121b"
set -g @thm_prod_fg    "#ffffff"
set -g @thm_test       "#3eb0c0"
set -g @thm_test_bg    "#132a2e"
set -g @thm_test_fg    "#151517"

# Shared script-local fzf color string (read via `tmux show -gqv @thm_fzf_colors`)
set -g @thm_fzf_colors "bg:#151517,bg+:#2a2a2a,fg:#e0dedf,fg+:#eaf5f5,hl:#6fa3fd,hl+:#c48fff,info:#5fa9b4,prompt:#6fa3fd,pointer:#c48fff,marker:#d9ba6f,spinner:#c48fff,header:#8a8a8a,border:#4b4b4b,gutter:#151517"

# tmux 3.8 Native Dark Theme Layer (unifies built-in surfaces)
set -s  theme                  detect
set -sF dark-theme-black       "#{@thm_bg_float}"
set -sF dark-theme-dark-grey   "#{@thm_surface}"
set -sF dark-theme-light-grey  "#{@thm_subtext}"
set -sF dark-theme-white       "#{@thm_fg}"
set -sF dark-theme-red         "#{@thm_prod}"
set -sF dark-theme-green       "#{@thm_green}"
set -sF dark-theme-yellow      "#{@thm_yellow}"
set -sF dark-theme-blue        "#{@thm_blue}"
set -sF dark-theme-cyan        "#{@thm_cyan}"
set -sF dark-theme-magenta     "#{@thm_purple}"

# Toggleable icon tokens (evaluated dynamically via #{E:@ui_ico_*})
set -g @ui_ico_ssh      "#{?#{==:#{@ui_icons},1},󰣀 ,}"
set -g @ui_ico_ka_on    "#{?#{==:#{@ui_icons},1},󰐷 ,● }"
set -g @ui_ico_ka_pause "#{?#{==:#{@ui_icons},1},󰏤 ,‖ }"
set -g @ui_ico_shield   "#{?#{==:#{@ui_icons},1},󰒃 ,}"
set -g @ui_ico_zoom     "#{?#{==:#{@ui_icons},1},󰊓 ,}"
