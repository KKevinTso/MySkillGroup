---
name: feishu-docx-replicate
description: 把用户指定的飞书或 Lark 云文档链接完整复刻成本地 Markdown，包括只有查看权限、不能下载也不能编辑的 docx 和 wiki 文档。用户给出 feishu.cn、larksuite.com、larkoffice.com 链接，或要求导出、备份、抓取、复刻飞书文档全文时使用。只读取当前账号本来就能打开的文档，不绕过登录。
---

# 飞书文档全文复刻

把一篇用户已经能打开的飞书新版文档保存成 Markdown。阅读权限会把正文下发给页面；「不能下载」拦的是导出 docx、pdf 和文件下载，「不能编辑」拦的是写接口。本技能读的是页面渲染用的正文接口，不调用导出接口。

只处理当前登录用户本来就能打开的文档。打不开、需要别人的账号、或者用户没有查看权限时，停下来说明原因。不要去猜登录密码，不要把 Cookie、`passport`、`sl_session`、`_csrf_token` 贴进对话、命令行参数、日志或提交记录。

## 何时使用

- 用户给出 `feishu.cn`、`larksuite.com` 或 `larkoffice.com` 的 `/docx/`、`/wiki/` 链接，要求留下全文。
- 文档可以滚动看完，但没有下载、导出或编辑权限。

电子表格、多维表格、思维笔记本身不是新版文档。链接如果解析成这些类型，直接说明本技能复刻不了那种正文，不要假装把格子导出来了。

## 做法

优先走「浏览器已登录」路径，不要先要 Cookie 文件。

1. 用户先在浏览器里登录飞书，并确认能打开目标文档。
2. 助手跳过登录：不要输入账号密码，不要向用户索要 Cookie，不要把 Cookie 打进对话或日志。
3. 用已登录的浏览器打开文档链接。若仍停在登录页，停下来等用户登好再说一声。
4. 在页面上下文里拉取 `client_vars`（带上页面自身凭证），或对本地 Chrome 调试端口用 `--cdp` 静默复用会话后跑脚本。
5. 把结果写成 Markdown。

公开文档可以直接跑：

```bash
python3 .cursor/skills/feishu-docx-replicate/scripts/replicate_feishu_docx.py \
  'https://<租户>.feishu.cn/docx/<token>' \
  --out output/<token>
```

用户已在本机 Chrome 登录，且开了远程调试时：

```bash
python3 .cursor/skills/feishu-docx-replicate/scripts/replicate_feishu_docx.py \
  'https://<租户>.feishu.cn/docx/<token>' \
  --cdp http://127.0.0.1:9222 \
  --out output/<token>
```

浏览器侧已经存好 `blocks.json` 时，只做转换：

```bash
python3 .cursor/skills/feishu-docx-replicate/scripts/replicate_feishu_docx.py \
  --from-blocks output/<token>/blocks.json \
  --out output/<token>
```

脚本会：

1. 打开文档页，或附着到已登录浏览器会话。
2. 知识库链接先换成真实文档 token。
3. 拉取 `client_vars`，按 cursor 翻页，再把 `skip_blocks` 里的表格单元格补齐。
4. 按块树写成一篇 Markdown。图片能预览就存到 `assets/`，不能预览就留下说明。
5. 写 `report.json`，标明块数量、未拉到的子块、没保存下来的图片和内嵌表格。

产物：

```text
output/<token>/
  document.md
  blocks.json
  report.json
  assets/
```

`output/` 已在仓库 `.gitignore` 里。不要把复刻结果、Cookie 或文档 HTML 提交上去。

## 登录态

默认假设用户会提前在浏览器里登好飞书。助手先跳过登录步骤。

只有在没有可用浏览器会话、又必须无人值守跑脚本时，才使用本地 Cookie 文件：

```bash
python3 .cursor/skills/feishu-docx-replicate/scripts/replicate_feishu_docx.py \
  'https://<租户>.feishu.cn/docx/<token>' \
  --cookie-file "$FEISHU_COOKIE_FILE" \
  --out output/<token>
```

Cookie 只从文件读取，内容永远不要出现在参数、对话或提交记录里。文件用完可以删。

## 交付前检查

读 `report.json` 再把结果告诉用户：

- `incomplete` 为 false，且 `missing_children` 为空，才说全文已经复刻。
- `images.unavailable`、`placeholders` 里列出的画板、电子表格、多维表格、附件，要逐项说明没有进 Markdown 正文。
- 退出码 2 只说明缺登录态，不要编造文档内容。

接口字段和分页规则在 [references/api.md](references/api.md)。飞书改了页面模板、脚本报找不到正文时再看它。

## 示例

地平线这篇文档没有访客权限：`https://horizonrobotics.feishu.cn/docx/KBJbdL4GIopB4JxAwm4cYuCqnKf`。

用户会先在浏览器登录飞书时：助手跳过登录，等文档页真正打开后再抓 `client_vars`。若仍停在 `accounts.feishu.cn` 登录页，不要自己登，等用户扫码或登录完成后再继续。
