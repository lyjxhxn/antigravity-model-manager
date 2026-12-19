# Antigravity Model Manager

Antigravity 自定义模型管理工具（Windows GUI，Python + tkinter，纯标准库）。

配合 [antigravity-add-model](https://github.com/vahapogut/antigravity-add-model) 补丁使用，
直接管理 `~/.gemini/antigravity/custom_models.json`，不用切回英文界面添加模型。

## 前提：必须先装 antigravity-add-model 补丁

本工具只是配置管理器，本身不依赖补丁的代码；但自定义模型能出现在
Antigravity 列表里并真正发请求，靠的是 antigravity-add-model 补丁。
官方原版不读 `custom_models.json`，没装补丁时用本工具改配置不会有任何效果。
密钥的加密格式也是补丁定义的：本工具写入明文密钥并标记 `encrypted=false`，
由补丁在 Antigravity 启动时自动加密保存。

请先按 [antigravity-add-model](https://github.com/vahapogut/antigravity-add-model)
的说明装好补丁并确认自定义模型可用，再使用本工具。

## 功能

- 从 API 拉取模型列表，复选框勾选 = 已添加/将添加，取消勾选 = 将移除
- 支持上游四种协议 `apiFormat`：`openai` / `responses` / `anthropic` / `google`，
  拉取列表和测试都按所选协议发请求（Anthropic 用 `x-api-key`，Gemini 用 `x-goog-api-key`）
- 服务商预设：OpenAI、Anthropic、Google Gemini、OpenRouter、DeepSeek、Ollama、LM Studio，
  选中自动填链接和协议
- 测试连接（验链接+密钥+协议）和测试选中模型（发一条极短消息，显示耗时和回复片段）
- 搜索框实时过滤模型，勾选状态不丢失
- 上下分区：上块只管添加新模型，下块点选已有模型在右侧编辑面板改显示名/模型 ID/协议/链接/密钥/上下文/最大输出/启用开关
- 多选时只能批量改上下文/最大输出，链接密钥协议不许批量覆盖，避免误伤不同服务商的模型
- 所有修改先在内存里预览，底部显示未保存修改摘要，点「保存到配置文件」才一次性写入 JSON，写入前自动备份

## 使用

下载 Release 里的 `AntigravityModelManager.exe` 双击运行；或用 Python 直接运行：

```powershell
python AntigravityModelManager.py
```

注意：

- 修改配置前请完全退出 Antigravity（包括托盘图标），否则它退出时可能覆盖配置。
- 配置里的旧密钥是加密存的，本工具读不出来，拉取模型时需手动填密钥。
- 新填的密钥先以明文写入并标记 `encrypted=false`，Antigravity 下次启动会自动加密保存；
  加密完成前不要把 `custom_models.json` 发给任何人。
- 协议要和链接匹配：比如直连 Anthropic 官方 API 选 `anthropic`，中转站一般选 `openai`。
  给已有模型改协议，在下块点选它、在右侧编辑面板改完点「应用修改」。
- 添加时填了新链接但没填密钥，工具会先确认是否沿用模板密钥，避免密钥被发到新主机。

## 自动编译

- push 到 `main`：GitHub Actions 在 Windows 上编译，自动发布 Pre-release
  `v{APP_VERSION}-build.{run}`，含单文件 EXE + `SHA256SUMS.txt`。
- 打与 `APP_VERSION` 一致的 `vX.Y.Z` 标签：发布稳定版，Latest 只指稳定版。
- 手动触发 workflow：只生成构建产物，不发布 Release。

## License

MIT
