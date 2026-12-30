# config-tmux

一套偏“高频操作优先”的 tmux 配置（基于 XDG 路径），包含：

- `C-a` 作为 prefix（替代默认 `C-b`）
- 方向键/分屏/清屏等常用键位重映射
- `fzf` 弹窗 pane picker：跨 session/跨 window 合并、移动 pane，以及 window link/unlink
- 简单的 `ACTION` key table（用于少量“动作型”操作）

本仓库默认按 `tmux.conf` 入口加载 `conf/*.tmux`。

## 依赖

- `tmux`（本配置在 `tmux 3.6a` 下验证过）
- `fzf`（pane picker 需要）
- `zsh`（`conf/scripts/pane-tree-fzf.sh`）
- `bash`（`conf/scripts/popuptmux.sh`）

## 安装

将本仓库放到 `$XDG_CONFIG_HOME/tmux`（常见是 `~/.config/tmux`），确保入口文件为：

- `tmux.conf`（会 `source-file` 加载 `conf/base.tmux`、`conf/style.tmux`、`conf/unbind.tmux`、`conf/bind.tmux`）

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
- `status-left` 会按窗口选项 `@workspace_env`（如 `prod` 红 / `test` 青绿）动态着色，其余普通会话保持默认外观。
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

- `keepalive/tmux_keepalive_daemon.py`：守护脚本
- `keepalive/tmux_keepalive_control.json`：热重载控制配置

机制：通过 `tmux list-panes -a` 按配置动态发现目标 pane（以不可变 `pane_id` 追踪，支持窗口/pane 动态增删与重排）；仅在前景命令为 `ssh`、处于远端空闲提示符且屏幕 SHA-256 在 `idle_threshold_sec` 内无变化时发送静默 `tmux send-keys C-e`，避免干扰正在输入或输出中的终端。

常用配置字段（支持运行中热重载）：

- `sessions` / `windows` / `panes`：精确匹配的目标范围（如 `sessions: ["deploy"]` 覆盖该会话下所有窗口与 pane）
- `paused` / `paused_sessions` / `paused_windows` / `paused_panes`：全局、会话、窗口或 pane 级暂停开关
- `check_interval_sec` / `idle_threshold_sec` / `interval_sec`：巡检周期、空闲判定阈值、发送冷却间隔（秒）
- `pane_intervals` / `pane_idle_thresholds`：按 `pane_label > pane_id > window > session` 覆盖间隔或阈值

运行方式：

```bash
# 持续运行（默认读取同目录 tmux_keepalive_control.json）
python3 -u keepalive/tmux_keepalive_daemon.py

# 单次巡检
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

