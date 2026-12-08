# Codex Desktop MCP

An independent Windows MCP bridge for the **running Codex desktop and its existing chats**, with asynchronous task dispatch and a Gemini OAuth registration helper.

从 Gemini、ChatGPT 等支持远程 MCP 的客户端指挥本机正在运行的 Codex 桌面。执行和现有聊天都留在桌面端；不另建 CLI 执行器。

## 链路与能力

```text
网页 AI → Cloudflare MCP Portal（Managed OAuth）
       → 受 Access 保护的独立上游域名 → Cloudflare Tunnel
       → 本机 Streamable HTTP → stdio 桥接 → 桌面 app-tools 命名管道
```

- 动态转发当前桌面提供的原生工具，能力以当前安装版本为准。
- 查询项目、现有聊天、运行状态和聊天内容；搜索使用桌面接口，不扫描历史文件。
- 继续现有聊天、向正在执行的聊天追加要求，或按需创建新聊天。
- 写操作立即返回 `operationId`，通过 `codex_get_operation_status` 查询；稳定的 `client_request_id` 用于重试去重。
- 保留桌面聊天已有模型与设置，只有明确传入参数时才更改模型或推理强度。
- 工具 schema 转为客户端可接受的格式，调用前仍按原生 schema 验证；不伪造只读或删除真实破坏性提示。

这是桌面 **内部 app-tools 接口**的独立适配器，不是完整 App Server API 的公开实现。Windows、Python 3.11+、PowerShell 7 是当前目标；原部署使用 Python 3.13。桌面升级可能改变内部接口。

## 本机启动

下载仓库后，让 **Codex 桌面中的任务**在仓库目录执行以下命令。初始化需要桌面注入的 `CODEX_APP_TOOLS_PIPE_PATH` 和 `CODEX_THREAD_ID`；普通外部终端通常没有这些变量。

```powershell
pwsh -File ./Initialize.ps1 -OriginHostname codex-origin.example.com
./.local/venv/Scripts/python.exe ./run.py doctor
pwsh -File ./Start.ps1
```

将 `codex-origin.example.com` 替换成自己的上游域名。HTTP 监听 `127.0.0.1:18880`，端点为 `/mcp`。本地 HTTP 层不实现 OAuth；公网访问依赖下述 Portal 和 Access。

初次初始化保存私有配置到 `.local/`，重复运行保留现有配置。更改端口、域名或 cloudflared 路径时编辑 `.local/deployment.json`。可用 `CODEX_DESKTOP_MCP_HOME` 指定独立绝对运行目录；同一运行目录只启动一个桥接实例。

桌面重启后桥接会尝试重新发现 `codex-app-tools-*` 管道；如调用上下文失效，在桌面任务中执行 `Initialize.ps1 -RefreshDesktop`，再重启 HTTP。多实例环境应核对目标桌面，不保证自动发现能辨别多个同时运行的桌面实例。

```powershell
pwsh -File ./Stop.ps1 -HttpOnly
pwsh -File ./Start.ps1
```

`Stop.ps1` 仅停止本部署登记并核对过命令行的 HTTP/Tunnel 进程及子进程，保留 Codex 桌面。

## Cloudflare 接入

1. 自行准备域名、Cloudflare Tunnel 和 cloudflared。参考 [配置模板](examples/cloudflared.example.yml)，保存实际配置到 `.local/cloudflared.yml`，将独立上游域名指向本机 HTTP。
2. 给上游域名创建 Access 应用，允许 Portal 使用的服务身份访问；不要只加一个要求交互登录的网页策略后就假定 Portal 可通。
3. 在 MCP Portal 中添加这个远程 MCP 上游，配置匹配的 Access 服务凭据，检查工具发现和健康查询。
4. Portal 使用另一个对外域名，开启 Managed OAuth，并通过访问策略限定使用者。Gemini/ChatGPT 填写 **Portal 的 `/mcp` 地址**。
5. 检查未授权请求无法绕过 Portal 直达上游；随后在客户端完成 OAuth，先做只读健康检查。

```powershell
pwsh -File ./Start.ps1 -WithTunnel
```

脚本不会替你创建付费资源、Cloudflare 应用、Access 策略或账号授权。没有捆绑任何个人域名、Tunnel 凭据或 Cloudflare 账号配置，也不需要为了这条链路额外运行 Workers。

## Gemini：固定 OAuth 客户端

在原部署中，Gemini 最终通过“精确回调 URI + 固定 confidential 客户端 + `client_secret_post`”完成关联。遇到“必须关联账号”时可采用此方法；更换 Portal 域名本身没有被证明能解决该问题。

在 Gemini 添加 MCP 的“其他设置”复制完整重定向 URI。不要自行猜测、截短或使用别人账号的回调。以下 URI 仅为示例，不能直接使用：

```powershell
./.local/venv/Scripts/python.exe ./register_gemini.py `
  --server-url https://codex.example.com/mcp `
  --redirect-uri 'https://oauth-redirect.googleusercontent.com/r/example-callback'
```

脚本从 Portal 发现 OAuth 注册端点，登记 `client_secret_post` 客户端，将 ID 和密钥写入忽略目录 `.local/credentials/`，终端只显示文件位置。对同一资源、issuer、回调和认证方式复用已有登记，避免重复创建客户端；不自动续期或轮换已失效的客户端。

打开生成的 `.txt` 配置，把 **客户端 ID、客户端密钥都填入 Gemini**，由账号所有者完成登录授权。其他 OAuth 服务如不支持此发现路径，可通过 `--issuer` 指定授权服务器；本工具主要适配 Cloudflare MCP Portal，不声称兼容所有 OAuth 提供方。服务不支持动态注册时应在其管理端手工登记同样的回调和认证方式。

“始终允许”属于客户端自己的权限界面。桥接不能强制客户端显示或接受这个选项，不应通过错误标注工具绕过确认。

## 任务接口示例

先使用 `codex_list_projects`、`codex_list_project_chats` 或原生 `list_threads` 获取真实标识，再调用：

```json
{
  "operation_type": "send_message",
  "chat_id": "THREAD_ID_FROM_DESKTOP",
  "message": "继续当前任务，并补充测试结果。",
  "client_request_id": "a-stable-id-for-this-specific-request"
}
```

将以上参数交给 `codex_submit_task`；然后将返回编号作为 `operation_id` 传给 `codex_get_operation_status`。同一请求重试复用请求 ID，改变任务内容时使用新的 ID。原生写工具也支持额外的 `client_request_id`；省略则不提供客户端重试去重。

`accepted` 只代表桌面已接受派发。长任务通过后续查询取结果，避免把整个模型执行留在一次同步工具调用中。连接在派发中断开时，操作会标记 `unknown_after_transport_error` 或 `unknown_after_bridge_exit`；核对桌面后再决定是否另发，桥接不会自动重发不确定请求。因此不承诺跨所有崩溃场景的严格 exactly-once。

当前状态查询读取目标聊天的最近一轮，**不是固定绑定操作的历史 turn**。同一聊天连续发送多个任务后，应结合聊天内容核对，不把较新轮次的结果当作旧操作的精确完成证据。已受理的操作不因重启自动重复派发；尚未派发的 queued 操作在桥接恢复时继续处理。

## 测试与验证范围

```powershell
./.local/venv/Scripts/python.exe -m unittest discover -s tests -v
```

测试使用合成 schema、模拟桌面调用和模拟 OAuth HTTP，不产生模型费用，也不访问浏览器。原部署已验证真实桌面续聊、同轮追加、状态查询和重试去重，且账号所有者确认 Gemini 关联成功；原始日志、聊天内容和账号配置不公开。公开版的参数化打包不能替代每个新环境的端到端验收。

验收顺序：本机 doctor → HTTP 工具发现 → 受保护上游 → Portal 工具发现 → 客户端 OAuth → 经授权的短任务 → 长任务及动态追加 → 重连后复用请求 ID。

仓库附带 [Codex 技能](skills/codex-desktop-mcp/SKILL.md)，复制该技能目录到自己的 Codex skills 目录即可使用。MIT 协议；第三方与兼容性说明见 [NOTICE](NOTICE.md)。
