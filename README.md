# config-tmux

一套偏“高频操作优先”的 tmux 配置（基于 XDG 路径），包含：

- `C-a` 作为 prefix（替代默认 `C-b`）
- 方向键/分屏/清屏等常用键位重映射
- `fzf` 弹窗 pane picker：跨 session/跨 window 合并、移动 pane，以及 window link/unlink
- 简单的 `ACTION` key table（用于少量“动作型”操作）

本仓库默认按 `tmux.conf` 入口加载 `conf/*.tmux`。

## 依赖

- `tmux`（本配置基于 `tmux 3.8` 验证）
- `tpack`（插件管理，加载 `tmux-resurrect` / `tmux-continuum`；已移除 `tmux-sensible`，基础选项由 `conf/base.tmux` 直接维护）
- `fzf`（pane picker 需要）
- `zsh`（`conf/scripts/pane-tree-fzf.sh`）
- `bash`（`conf/scripts/popuptmux.sh`）

## 安装

将本仓库放到 `$XDG_CONFIG_HOME/tmux`（常见是 `~/.config/tmux`），确保入口文件为：

- `tmux.conf`（按顺序 `source-file` 加载 `conf/base.tmux`、`conf/theme.tmux`、`conf/style.tmux`、`conf/unbind.tmux`、`conf/bind.tmux`，最后执行 `run 'tpack init'`）

## 主题、视觉与 tmux 3.8 特性

- **主题与色板（`conf/theme.tmux`）**：集中定义核心色板、高对比度环境护栏色（`PROD` 红 / `TEST` 青绿）、共享 `@thm_fzf_colors`，并配置 tmux 3.8 原生 `set -s theme detect` 与 10 项 `dark-theme-*`。
- **图标回退（`@ui_icons`）**：默认 `1`（Nerd Font + Unicode）；在未安装 Nerd Font 的 SSH 或精简终端中，可临时执行 `tmux set -g @ui_icons 0`（或在 `conf/theme.tmux` 中改为 `"0"`）切换为纯 Unicode/ASCII 回退显示。
- **透明底部状态栏与动态环境护栏（`conf/style.tmux`）**：底部透明背景、`status-justify absolute-centre`、`window-style`/`window-active-style` 保持 `default` 以保留终端透明感；通过 `set -gu status-format` 恢复 tmux 3.8 默认状态栏格式（保留可点击窗口与 `tmux-continuum` 兼容）。窗口标签、边框、全局顶部窗格栏与 `status-left` 均按窗口选项 `@workspace_env`（`prod`/`test`）动态着色，优先级色条顺序为 `SYNC > PROD > TEST > PREFIX > COPY > ACTION > ZOOM > default`。
- **全局顶部窗格栏**：全局启用 `pane-border-status top`，展示窗格序号、当前命令、路径/标题（SSH 窗格标识 `ssh`），并联动 `@keepalive_pane` 显示保活异常或暂停状态。
- **tmux 3.8 浮层与 copy-mode 升级**：圆角 `popup-*` / `menu-*`、居中浮层消息（`message-style` / `message-command-style`）、`copy-mode-line-numbers hybrid` 混合行号与当前行高亮、右侧叠加式模态滚动条（`pane-scrollbars modal`），以及统一配色的 `tree-mode-*` / `display-panes-*` / `clock-mode-colour`。
- **终端能力重载幂等**：`conf/base.tmux` 使用 `set -su terminal-features` 配合命名键 `terminal-features[xterm]` 与 `terminal-features[alacritty]`（`RGB:usstyle:overline:hyperlinks:extkeys:sync`），避免重复 `prefix A r` 重载时数组膨胀。

## 快捷键（核心）

说明：以下 `prefix` 默认为 `C-a`。

- `prefix C-a`：发送 prefix（相当于原生 `C-b`）
- `prefix C-l`：清屏并 `clear-history`
- `prefix v`：左右分屏（在当前路径）
- `prefix s`：上下分屏（在当前路径）
- `C-h/j/k/l`：在 pane 间移动（若当前 pane 在跑 `vim/nvim` 则把按键交给 vim）
- `C-Up/Down/Left/Right`：调整 pane 大小（同样会避开 vim/nvim）
- `prefix j` / `prefix k`：下一个/上一个 window
- `prefix ;`：上一个 window（last-window）
- `prefix h` / `prefix l`：上一个/下一个 session（switch-client -p/-n）
- `prefix q`：确认后 kill 其它 panes（保留当前）
- `prefix X`：确认后 kill 当前 window
- `prefix Q`：确认后 kill 其它 windows（保留当前）
- `prefix t` / `prefix -`：打开/关闭一个名为 `popup` 的临时 session（popup 模式）
- `prefix g`：打开 pane picker（fzf 弹窗）

## ACTION（key table）

进入：`prefix A`

- `<` / `>`：与前/后一个 window 交换位置（执行后仍停留在 `ACTION`）
- `y`：切换 `synchronize-panes` 并提示状态
- `r`：重载配置（`source-file "$XDG_CONFIG_HOME/tmux/tmux.conf"`）
- `c`：进入 `customize-mode -Z`

状态栏会显示当前 key table（例如 `ACTION`）；当开启 `synchronize-panes`（`prefix A y`）时，左侧状态栏会显示红底 `SYNC` 警示。

## 声明式工作空间（`sessions/`）

- 通用加载器：`conf/scripts/session-manager.sh`（支持 `ensure` / `open` / `pick` / `candidates` / `restyle-all` / `list`）
- 共享模板：`sessions/<name>.sh`（示例见 `sessions/example.sh.example`）
- 私有模板：`sessions/local/<name>.sh`（已加入 `.gitignore`，优先级高于共享模板）
- 约定：模板实现 `workspace_create <session>` 与可选的 `workspace_apply_style <session>`，内部通过 `tmux_cmd` 调用 tmux；当会话已存在时 `ensure`/`open` 绝不增删或重置已有窗口与 pane，仅在缺少 `@workspace_styled=1` 时幂等补挂样式。
- `resurrect` 恢复联动：`@resurrect-hook-post-restore-all` 会在恢复完成后自动执行 `session-manager.sh restyle-all` 无损重挂样式；`@resurrect-processes` 默认不含 `ssh`，避免恢复时自动重放连接。
- 窗口只需声明 `@workspace_env`（如 `prod` / `test`），无需硬编码颜色；`conf/style.tmux` 会自动为 `status-left`、窗口标签、边框及全局顶部窗格栏动态着色，其余普通会话保持默认外观。
- 配合 shell 函数 `tm [name]`：有参直接精确匹配打开/新建，无参通过 `fzf` 合并选择运行中会话与可用模板。

## Pane Picker（`prefix g`）

文件：`conf/scripts/pane-tree-fzf.sh`

- `Enter` / `Ctrl-j`：把“光标所在 pane”加入当前 window；若同时 `Tab` 标记了更多 panes，会一起 join
- `Tab`：多选标记 panes
- `Ctrl-o`：把“已标记 panes”移动到“光标所在 pane 的 window”（用于快速把一组 panes 聚合到同一个 window）
- `Ctrl-l` / `Alt-Enter`：对“光标所在 window”做 link/unlink 切换（是否链接到当前 session）

可选环境变量：

- `TMUX_PANE_PICKER_WIDTH` / `TMUX_PANE_PICKER_HEIGHT`
- `TMUX_PANE_PICKER_PREVIEW_LINES`
- `TMUX_PANE_PICKER_PREVIEW_WINDOW`（为空时自动选择 preview 位置）

## copy-mode-vi

文件：`conf/copymodevi.tmux`

- `v` 开始选择，`y` 复制，`Esc` 取消
- `C-h/j/k/l`：在 copy-mode 里也能切换 pane
- `M-h/j/k/l`：在 copy-mode 里微调 pane 大小

## SSH 保活守护（keepalive）

- `keepalive/tmux_keepalive.py`（建议软链到 `~/.local/bin/tmux-keepalive`）：命令行开关与状态管理工具（内置单例锁与日志大小上限清理，超过 2 MB 自动清空，不堆积历史日志）
- `keepalive/tmux_keepalive_daemon.py`：守护脚本（运行时锁与日志默认位于 `$XDG_STATE_HOME/tmux/keepalive/daemon.{lock,log}`，未设置时为 `~/.local/state/tmux/keepalive/`）
- `keepalive/tmux_keepalive_control.json`：热重载控制配置（本机运行时状态文件，已被 `.gitignore` 忽略；新环境可从 `keepalive/tmux_keepalive_control.json.example` 复制或交由 `tmux-keepalive` / 内置默认配置自动生成）

机制：通过 `tmux list-panes -a` 按配置动态发现目标 pane（以不可变 `pane_id` 追踪，支持窗口/pane 动态增删与重排）；仅在前景命令为 `ssh`、处于远端空闲提示符且屏幕 SHA-256 在 `idle_threshold_sec` 内无变化时发送静默 `tmux send-keys C-e`，避免干扰正在输入或输出中的终端。守护进程支持排他 `flock` 单例保护，重复启动会以退出码 `2` 拒绝。

- 状态栏与窗格栏联动：守护进程写入 `@keepalive_state`（兼容 `tmux-keepalive status` 与守护存活判定）与全局汇总 `@keepalive_health`/`@keepalive_detail`（所有 session 右下角按优先级显示：目标会话未启动或守护未运行时隐藏；异常断线红底 `KA N↓`；全局暂停橙色 `KA`、局部暂停橙色 `KA Np`；无 `ssh` 窗格灰色 `KA 0`；全部健康绿色 `KA`），同时在 `@keepalive_pane` 上为对应顶部窗格栏标注 `KA:paused` / `KA:disc`。

常用配置字段（支持运行中热重载）：

- `sessions` / `windows` / `panes`：精确匹配的目标范围（如 `sessions: ["deploy"]` 覆盖该会话下所有窗口与 pane）
- `paused` / `paused_sessions` / `paused_windows` / `paused_panes`：全局、会话、窗口或 pane 级暂停开关
- `check_interval_sec` / `idle_threshold_sec` / `interval_sec`：巡检周期、空闲判定阈值、发送冷却间隔（秒）
- `pane_intervals` / `pane_idle_thresholds`：按 `pane_label > pane_id > window > session` 覆盖间隔或阈值

运行方式：

```bash
# 一键切换（运行中 -> 停止；已暂停 -> 恢复；已停止 -> 后台启动）
tmux-keepalive

# 启停、重启与目标级暂停/恢复
tmux-keepalive on            # 或 start
tmux-keepalive off           # 或 stop（支持 --force）
tmux-keepalive restart       # 支持 --keep-paused
tmux-keepalive pause [target ...]
tmux-keepalive resume [target ...]   # 支持 --all 清空目标暂停列表
tmux-keepalive toggle deploy:1       # 切换指定 session / window / pane 暂停态

# 状态、探测与日志
tmux-keepalive status        # 支持 --json
tmux-keepalive is-active     # 退出码：0=active 2=paused 3=stopped（支持 -q）
tmux-keepalive logs -n 40    # 支持 -f 持续跟踪

# 直接调用守护脚本做单次巡检
python3 -u keepalive/tmux_keepalive_daemon.py --once
```

### 远端发送硬门禁（`tmux-safe-send`）

- `keepalive/tmux_safe_send.py`（建议软链到 `~/.local/bin/tmux-safe-send`）：复用 `tmux_keepalive_daemon.py` 的提示符/断线正则，在发送命令前按不可变 `pane_id` 加 `flock` 并发锁并执行 Fail-Closed 校验，防止并发会话把命令盲发进本机 `zsh`、堡垒机密码框或错误主机。
- 校验顺序：`pane_in_mode==0 && pane_dead==0` → `pane_current_command==ssh` → 末行命中远端提示符（若未命中则检查末 6 行认证/断线标记，默认拒绝 `busy` 状态）→ 可选 `--expect-host` 校验 → 使用 `send-keys -l --` 字面发送（永不在失败时自动发送 `C-c`）。
- 退出码：`0=通过/已发送`、`1=参数/载荷/tmux错误`、`2=非ssh`、`3=认证/断线态`、`4=busy`、`5=主机不匹配`、`6=并发锁超时`、`7=copy-mode/dead`。

```bash
# 仅只读核验状态与目标主机
tmux-safe-send -t deploy:2.1 --check-only --expect-host app-test-01 --json

# 安全发送命令（或通过 --stdin 传入多行/含特殊字符命令）
tmux-safe-send -t deploy:2.1 --expect-host app-test-01 -- 'ls -la'
```

