#--------------------------------------------------------------#
##          Style                                             ##
#--------------------------------------------------------------#

# Clean up legacy options & preserve terminal transparency
set -gu @active_pane_info
set -gu status-format                 # restore tmux 3.8 default (clickable ranges + continuum)
set -gw window-style        default
set -gw window-active-style default

# ==================== Status Bar Shell ====================
set -g  status               on
set -g  status-position      bottom
set -g  status-justify       absolute-centre
set -g  status-left-length   50
set -g  status-right-length  60
set -gF status-style         "fg=#{@thm_subtext},bg=default"
set -gF status-left-style    "fg=#{@thm_fg},bg=default"
set -gF status-right-style   "fg=#{@thm_subtext},bg=default"

# ==================== Popups, Menus, Messages, Copy/Tree ====================
set -gw  popup-border-lines                rounded
set -gwF popup-style                       "fg=#{@thm_fg},bg=#{@thm_bg_float}"
set -gwF popup-border-style                "fg=#{@thm_muted},bg=#{@thm_bg_float}"
set -g   menu-border-lines                 rounded
set -gF  menu-style                        "fg=#{@thm_fg},bg=#{@thm_bg_float}"
set -gF  menu-border-style                 "fg=#{@thm_muted},bg=#{@thm_bg_float}"
set -gF  menu-selected-style               "fg=#{@thm_fg_bright},bg=#{@thm_surface},bold"

set -gF  message-style                     "fg=#{@thm_fg_bright},bg=#{@thm_bg_float},fill=#{@thm_bg_float},width=60%,align=centre"
set -gF  message-command-style             "fg=#{@thm_yellow},bg=#{@thm_bg_float},fill=#{@thm_bg_float},width=60%,align=centre"
set -gF  prompt-cursor-colour              "#{@thm_blue}"
set -g   prompt-cursor-style               bar

set -gwF mode-style                        "fg=#{@thm_fg_bright},bg=#{@thm_surface_hi},bold"
set -gwF copy-mode-selection-style         "fg=#{@thm_fg_bright},bg=#{@thm_surface_hi}"
set -gwF copy-mode-match-style             "fg=#{@thm_bg_float},bg=#{@thm_cyan}"
set -gwF copy-mode-current-match-style     "fg=#{@thm_bg_float},bg=#{@thm_purple},bold"
set -gwF copy-mode-mark-style              "fg=#{@thm_bg_float},bg=#{@thm_yellow},bold"
set -gwF copy-mode-position-style          "fg=#{@thm_bg_float},bg=#{@thm_yellow},bold"
set -gw  copy-mode-line-numbers            hybrid
set -gwF copy-mode-line-number-style       "fg=#{@thm_muted}"
set -gwF copy-mode-current-line-number-style "fg=#{@thm_yellow},bold"
set -gw  copy-mode-current-line-style      "bg=#232326"

set -gw  pane-scrollbars                   modal
set -gw  pane-scrollbars-position          right
set -gwF pane-scrollbars-style             "fg=#{@thm_blue},bg=#{@thm_surface},width=1,pad=0"

set -gwF tree-mode-border-style            "fg=#{@thm_muted},bg=#{@thm_bg_float}"
set -gwF tree-mode-selection-style         "fg=#{@thm_fg_bright},bg=#{@thm_surface},bold"
set -gwF display-panes-colour              "#{@thm_subtext}"
set -gwF display-panes-active-colour       "#{@thm_blue}"
set -gwF display-panes-border-style        "fg=#{@thm_muted},bg=#{@thm_bg_float}"
set -gwF clock-mode-colour                 "#{@thm_blue}"

# ==================== Pane Borders & Global Top Bar ====================
set -gw pane-border-lines        single
set -gw pane-border-indicators   colour
set -gw pane-border-status       top
set -gw pane-border-style        "#{?#{==:#{@workspace_env},prod},fg=#{@thm_red_soft},#{?#{==:#{@workspace_env},test},fg=#{@thm_cyan},fg=#{@thm_border}}}"
set -gw pane-active-border-style "#{?#{==:#{@workspace_env},prod},fg=#{@thm_prod},#{?#{==:#{@workspace_env},test},fg=#{@thm_test},fg=#{@thm_blue}}}"

set -g  @ui_pane_ka       "#{?#{==:#{@keepalive_pane},paused}, #[fg=#{@thm_orange}]KA:paused,#{?#{==:#{@keepalive_pane},disc}, #[fg=#{@thm_prod}#,bold]KA:disc,}}"
set -g  @ui_border_prod   "#{?pane_active,#[fg=#{@thm_prod_fg}#,bg=#{@thm_prod}#,bold] #{E:@ui_ico_shield}PROD #[default] #[fg=#{@thm_prod}#,bold]P#P #[fg=#{@thm_fg_bright}#,nobold]#{=/32/…:pane_title} #[fg=#{@thm_subtext}](#{pane_current_command})#{E:@ui_pane_ka} ,#[fg=#{@thm_prod}#,bg=#{@thm_prod_bg}#,bold] PROD #[default] #[fg=#{@thm_red_soft}]P#P #{=/28/…:pane_title} (#{pane_current_command})#{E:@ui_pane_ka} }"
set -g  @ui_border_test   "#{?pane_active,#[fg=#{@thm_test_fg}#,bg=#{@thm_test}#,bold] #{E:@ui_ico_shield}TEST #[default] #[fg=#{@thm_test}#,bold]P#P #[fg=#{@thm_fg_bright}#,nobold]#{=/32/…:pane_title} #[fg=#{@thm_subtext}](#{pane_current_command})#{E:@ui_pane_ka} ,#[fg=#{@thm_test}#,bg=#{@thm_test_bg}#,bold] TEST #[default] #[fg=#{@thm_cyan}]P#P #{=/28/…:pane_title} (#{pane_current_command})#{E:@ui_pane_ka} }"
set -g  @ui_border_normal "#{?pane_active, #[fg=#{@thm_blue}]●#[fg=#{@thm_fg_bright}#,bold] P#P #[fg=#{@thm_subtext}#,nobold]#{pane_current_command} #[fg=#{@thm_muted}]·#[fg=#{@thm_subtext}] #{?#{==:#{pane_current_command},ssh},#{=/28/…:pane_title},#{b:pane_current_path}}#{?#{==:#{pane_current_command},ssh}, #[fg=#{@thm_cyan}]#{E:@ui_ico_ssh}ssh,}#{E:@ui_pane_ka} , #[fg=#{@thm_muted}]○ P#P #{pane_current_command} · #{?#{==:#{pane_current_command},ssh},#{=/24/…:pane_title},#{b:pane_current_path}}#{?#{==:#{pane_current_command},ssh}, ssh,}#{E:@ui_pane_ka} }"
set -gw pane-border-format "#{?#{==:#{@workspace_env},prod},#{E:@ui_border_prod},#{?#{==:#{@workspace_env},test},#{E:@ui_border_test},#{E:@ui_border_normal}}}"

# ==================== Window Tabs (Centre) ====================
set -gw  window-status-separator      "  "
set -gw  window-status-style          "#{?#{==:#{@workspace_env},prod},fg=#{@thm_prod}#,bg=#{@thm_prod_bg},#{?#{==:#{@workspace_env},test},fg=#{@thm_test}#,bg=#{@thm_test_bg},fg=#{@thm_subtext}#,bg=default}}"
set -gw  window-status-current-style  "#{?#{==:#{@workspace_env},prod},fg=#{@thm_prod_fg}#,bg=#{@thm_prod}#,bold,#{?#{==:#{@workspace_env},test},fg=#{@thm_test_fg}#,bg=#{@thm_test}#,bold,fg=#{@thm_fg_bright}#,bg=#{@thm_surface}#,bold}}"
set -gwF window-status-activity-style "fg=#{@thm_yellow},bold"
set -gwF window-status-bell-style     "fg=#{@thm_prod},bold"
set -gw  window-status-format         " #I:#W "
set -gw  window-status-current-format "#{?#{==:#{@workspace_env},prod}, #I:#W ,#{?#{==:#{@workspace_env},test}, #I:#W ,#[fg=#{@thm_blue}]▎#[default] #I:#W }}"

# ==================== Status Left & Right ====================
# Priority bar color: SYNC > PROD > TEST > PREFIX > COPY > ACTION > ZOOM > default
set -g @ui_bar_color  "#{?pane_synchronized,#{@thm_prod},#{?#{==:#{@workspace_env},prod},#{@thm_prod},#{?#{==:#{@workspace_env},test},#{@thm_test},#{?client_prefix,#{@thm_purple},#{?pane_in_mode,#{@thm_yellow},#{?#{s/^root$//:client_key_table},#{@thm_green},#{?window_zoomed_flag,#{@thm_purple},#{@thm_blue}}}}}}}}"
set -g @ui_badge_sync "#{?pane_synchronized, #[fg=#{@thm_prod_fg}#,bg=#{@thm_prod}#,bold] SYNC #[default],}"
set -g @ui_badge_env  "#{?#{==:#{@workspace_env},prod}, #[fg=#{@thm_prod_fg}#,bg=#{@thm_prod}#,bold] #{E:@ui_ico_shield}PROD #[default],#{?#{==:#{@workspace_env},test}, #[fg=#{@thm_test_fg}#,bg=#{@thm_test}#,bold] #{E:@ui_ico_shield}TEST #[default],}}"
set -g @ui_badge_mode "#{?client_prefix, #[fg=#{@thm_bg_float}#,bg=#{@thm_purple}#,bold] PREFIX #[default],#{?pane_in_mode, #[fg=#{@thm_bg_float}#,bg=#{@thm_yellow}#,bold] COPY #[default],#{?#{s/^root$//:client_key_table}, #[fg=#{@thm_bg_float}#,bg=#{@thm_green}#,bold] #{client_key_table} #[default],}}}"
set -g @ui_badge_zoom "#{?window_zoomed_flag, #[fg=#{@thm_purple}#,bold]#{E:@ui_ico_zoom}Z#[default],}"
set -g status-left    "#[fg=#{E:@ui_bar_color}]▊#[fg=#{@thm_fg_bright},bold] #S#[default]#{E:@ui_badge_sync}#{E:@ui_badge_env}#{E:@ui_badge_mode}#{E:@ui_badge_zoom} "

set -g @ui_badge_ssh   "#{?#{==:#{pane_current_command},ssh},#[fg=#{@thm_cyan}]#{E:@ui_ico_ssh}SSH#[default]  ,}"
set -g @ui_badge_ka    "#{?#{@keepalive_state},#{?#{==:#{@keepalive_health},disc},#[fg=#{@thm_prod_fg}#,bg=#{@thm_prod}#,bold] KA #{@keepalive_detail} #[default]  ,#{?#{==:#{@keepalive_health},paused},#[fg=#{@thm_orange}]#{E:@ui_ico_ka_pause}KA#[default]  ,#{?#{==:#{@keepalive_health},partial_paused},#[fg=#{@thm_orange}]#{E:@ui_ico_ka_pause}KA #{@keepalive_detail}#[default]  ,#{?#{==:#{@keepalive_health},no_ssh},#[fg=#{@thm_subtext}]#{E:@ui_ico_ka_on}KA #{@keepalive_detail}#[default]  ,#{?#{==:#{@keepalive_health},active},#[fg=#{@thm_green}]#{E:@ui_ico_ka_on}KA#[default]  ,}}}}},}"
set -g @ui_badge_panes "#{?#{e|>:#{window_panes},1},#[fg=#{@thm_muted}]#{window_panes}p#[default]  ,}"
set -g status-right    "#{E:@ui_badge_ssh}#{E:@ui_badge_ka}#{E:@ui_badge_panes}#[fg=#{@thm_subtext}]%H:%M #[default]"
