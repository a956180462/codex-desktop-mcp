# Gemini 账号关联排查

## 已验证的方法

原部署在精确回调匹配、固定 confidential 客户端、认证方式 `client_secret_post` 下完成 Gemini 关联。该经验不代表所有“必须关联账号”都由同一原因引起。

1. 核对填写的是 Portal 的 MCP 地址，而非要求 Access 交互登录的上游地址。
2. 检查公开 OAuth 元数据、issuer、注册端点、资源地址是否对应。上游健康和 OAuth 登录跳转成功都不等于 Google 已完成令牌交换。
3. 获取 Gemini “其他设置”中复制的完整重定向 URI；使用账号所有者自己的精确值，不使用公共示例或其他人的值。
4. 运行仓库的 `register_gemini.py --server-url <Portal-MCP-URL> --redirect-uri <exact-URI>`。脚本登记 `client_secret_post`，检查返回方法、回调和密钥，并将配置留在本机忽略目录。需要时指定 `--issuer`。
5. 在 Gemini 填入生成的客户端 ID 和客户端密钥，二者均不可留空，由账号所有者授权。没有浏览器操作授权时，只处理后端并告知填写项。

同一资源、issuer、回调和认证方式重复运行应复用登记。回调改变则创建新客户端；失效凭据不能靠反复重试恢复，应根据授权服务器实际错误处理。

## 不要混淆

- 只创建支持 `client_secret_basic` 的客户端，不等于支持发送 POST body 密钥的客户端。
- Cloudflare 服务令牌是 Portal 访问上游 Access 的机器身份，不能填入 Gemini 的 OAuth 客户端 ID/密钥框。
- Portal OAuth 成功不代表桌面管道正常；分别验证两段。
- 更换域名本身没有被验证为账号关联修复，保留稳定入口优先。
- 工具注解不会替客户端完成账号关联，也不能强制开启“始终允许”。
