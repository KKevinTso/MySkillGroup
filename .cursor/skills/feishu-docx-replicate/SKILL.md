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

在仓库根目录运行：

```bash
python3 .cursor/skills/feishu-docx-replicate/scripts/replicate_feishu_docx.py \
  'https://<租户>.feishu.cn/docx/<token>' \
  --out output/<token>
```

需要登录时加上用户自己放在本地的 Cookie 文件。路径可以用环境变量，避免写进 shell 历史以外的地方；Cookie 的内容永远不要出现在参数里：

```bash
python3 .cursor/skills/feishu-docx-replicate/scripts/replicate_feishu_docx.py \
  'https://<租户>.feishu.cn/docx/<token>' \
  --cookie-file "$FEISHU_COOKIE_FILE" \
  --out output/<token>
```

脚本会：

1. 打开文档页。公开文档用访客会话；内部文档用 Cookie 文件里的登录态。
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

## 登录态怎么准备

脚本返回退出码 2 时，当前环境没有能看这篇文档的登录态。请用户在已经登录、并且能打开这篇文档的浏览器里自己导出 Cookie，保存成本地文件，然后只告诉你文件路径。

文件可以是下面任意一种：

- 一行请求头里的 Cookie 串：`name=value; name2=value2`
- Netscape `cookies.txt`
- JSON 数组：`[{"name":"...","value":"..."}]`

Chrome 的取法：打开这篇文档，开发者工具 Network 里选中任意一条发往该租户域名的请求，把请求头 `Cookie` 的值存进本地文件。不要把这行内容发给助手。这份文件等同于登录凭证，用完可以删掉。

拿到路径之后重新运行脚本，不要改去调用导出接口。

## 交付前检查

读 `report.json` 再把结果告诉用户：

- `incomplete` 为 false，且 `missing_children` 为空，才说全文已经复刻。
- `images.unavailable`、`placeholders` 里列出的画板、电子表格、多维表格、附件，要逐项说明没有进 Markdown 正文。
- 退出码 2 只说明缺登录态，不要编造文档内容。

接口字段和分页规则在 [references/api.md](references/api.md)。飞书改了页面模板、脚本报找不到正文时再看它。

## 示例

地平线这篇文档没有访客权限。未带 Cookie 时，打开 `https://horizonrobotics.feishu.cn/docx/KBJbdL4GIopB4JxAwm4cYuCqnKf` 会跳到飞书登录页，脚本应退出码 2。带上能打开它的账号 Cookie 之后，才会写出 `document.md`。
