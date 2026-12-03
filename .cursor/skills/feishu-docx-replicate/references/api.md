# 飞书新版文档读取接口

只读当前账号已经能打开的文档。不调用导出接口，所以「不能下载、不能编辑」不影响正文复刻。禁止复制只拦剪贴板，页面渲染数据里仍然有正文。

## 链接

```text
https://<租户>.feishu.cn/docx/<token>
https://<租户>.feishu.cn/wiki/<token>
https://<租户>.larksuite.com/docx/<token>
```

知识库链接先解析真实文档 token：

```text
GET /space/api/wiki/v2/tree/get_node/?wiki_token=<token>
```

响应里的 `data.node.obj_token` 才是正文接口要用的 id。来自知识库时，正文请求再带上 `wiki_space_id`、`container_type=wiki2.0`、`container_id=<wiki_token>`。

## 正文

```text
GET /space/api/docx/pages/client_vars?id=<token>&mode=7&limit=239
```

长文档的 `data.has_more` 为 true 时，用 `data.cursor` 继续请求，直到没有新 cursor。`next_cursors` 里的游标同样要跟完。

表格单元格经常不在首屏，块 id 出现在 `skip_blocks` 里。对每个 id 再请求一次：

```text
GET /space/api/docx/pages/client_vars?id=<token>&mode=4&limit=239&block_id=<表格块 id>
```

公开文档的首屏也可能嵌在 HTML 里，而不是第一次接口调用：

```js
window.DATA = Object.assign({}, window.DATA, { clientVars: Object({ ... }) })
```

`Object(` 后面的对象就是 `clientVars`，里面有 `data.block_map`、`data.block_sequence`、`data.cursor`、`data.has_more`。

## 块

按页面块的 `children` 递归，不要按字典顺序。正文在：

```text
data.text.initialAttributedTexts.text
data.text.initialAttributedTexts.attribs
data.text.apool.numToAttrib
```

`attribs` 是 Etherpad 风格的操作串：`*N` 叠加属性号 N（36 进制），`|N` 改成只保留属性号 N，`+N` 消费接下来 N 个 UTF-16 代码单元。属性号对应 `numToAttrib` 里的 `[key, value]`，常见 key 有 `bold`、`italic`、`strikethrough`、`inlineCode`、`link`、`equation`、`inline-component`。

代码块如果 `type` 是 `fallback`，语言和正文在 `snapshot.type == code` 的 `snapshot.text` 与 `snapshot.language`。

表格用 `rows_id`、`columns_id`、`cell_set`。`cell_set` 的键是行 id 加列 id，值里的 `block_id` 指向单元格，单元格正文在它的子块里。

## 图片

先请求预览，阅读权限通常够用：

```text
GET /space/api/box/stream/download/preview/<file_token>?preview_type=16
```

返回不是图片时保留说明文字和 token，并在 `report.json` 里记一笔。不要改走需要下载权限的导出接口。

## 登录态

接口使用浏览器里该租户站点的 Cookie。`_csrf_token` 放到请求头 `X-CSRFToken`。Cookie 只从本地文件读取，不打印、不写进仓库。
