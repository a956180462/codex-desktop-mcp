---
name: codex-desktop-mcp
description: 部署、维护或排查远程 MCP 到正在运行的 Windows Codex 桌面及其现有聊天的桥接，包括 Cloudflare Portal/Tunnel、异步任务去重和 Gemini OAuth 账号关联。
---

# 桌面 Codex 远程 MCP

使用本技能连接真实桌面现有聊天。实现与启动脚本来自 https://github.com/a956180462/codex-desktop-mcp 。先定位已有部署；已有可用桥接时在原现场修复，保留运行目录、数据库和 OAuth 登记，不重复部署。

## 关键判断

- 用户要指挥桌面现有聊天时，使用桌面 app-tools 命名管道。独立启动 `codex app-server`、CLI worker 或扫描历史文件，不等同于连接正在运行的桌面。
- 当前实现针对 Windows 内部接口。通过实时 `tools/list` 判断支持能力，不把固定工具数量或某次桌面版本当作契约；不声称转发了完整 App Server API。
- 初始化需在 Codex 桌面任务上下文中运行，读取已有 `CODEX_APP_TOOLS_PIPE_PATH`、`CODEX_THREAD_ID` 及可选令牌/host。桌面不可用时报告问题，不启动替代执行器冒充桌面。
- 保留聊天现有模型、项目、审批与沙箱设置；用户明确要求更改时才传入覆盖参数。

## 办理流程

先读取仓库 README 和部署配置，执行 `run.py doctor` 验证管道；再按 HTTP、Tunnel、Access 上游、Portal、客户端 OAuth 的顺序定位故障。配置位于仓库 `.local/` 或 `CODEX_DESKTOP_MCP_HOME`，不要把原始配置和日志复制到公开 issue。

部署使用 `Initialize.ps1`、`Start.ps1`、`Stop.ps1`。公网采用独立上游域名和 Portal 域名，Portal 开 Managed OAuth，上游 Access 允许正确的服务身份。网页交互登录策略本身不代表机器到机器调用可达。只停止本部署拥有的进程，不重启用户桌面来代替诊断。

Gemini 提示必须关联账号时，读取 [OAuth 排查](references/oauth.md)。不要反复让用户重试，也不要在没有证据时将换域名、清缓存认定为修复。需要账号专属精确回调且现有资料没有时，再向用户索取该 URI。

写操作采用快速返回 `operationId` 再查询的异步方式。提交前生成稳定 `client_request_id`，相同请求重连复用原 ID；内容改变使用新 ID。`accepted` 不是任务完成。出现 unknown 状态先核对桌面，不自动补发。最近一轮查询并未精确绑定每个操作的历史 turn，连续多轮任务须核对聊天内容。

验收从只读检查开始。真实短任务、长任务、运行中追加和断线去重，需要按用户授权验证；不要为打包、文档或重复检查额外调用付费模型。客户端“始终允许”由客户端控制，保留真实工具注解，禁止把写操作伪装只读。

公开源码或分享诊断资料前，从源码白名单导出并检查全部发布文件和 Git 历史。排除真实域名、邮箱、凭据、账号/资源标识、回调、管道名、聊天及 turn ID、数据库、日志、测试快照和个人路径；示例使用 example.com 和合成标识。只发布清理后的新仓库，不把原工作区历史带入。技能只记录可复用方法，不记录用户个人配置。
