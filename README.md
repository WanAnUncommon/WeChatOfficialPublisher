# WeChat Official Publisher

用同一份 Markdown 生成公众号 HTML，或分别保存到微信公众号和 CSDN 的草稿箱。

## 安装与启动

在 Windows 上安装带有 Tkinter 和 Python Launcher 的稳定版 Python。下面以 Python 3.13 为例，在项目目录安装依赖：

```cmd
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
```

从旧版升级时，在已有虚拟环境中重新执行第二条命令，以安装包括 Playwright 在内的新依赖。CSDN 功能使用已安装的 Microsoft Edge 或 Google Chrome。

安装后双击项目根目录的 **启动微信文章助手.pyw**。启动文件优先使用项目的 `.venv` 环境。若 Windows 询问打开方式，请选择 Python Launcher。

## 在窗口中操作

1. 在「文章」页选择 Markdown 文件，或输入路径后按回车。窗口自动填入标题、作者和摘要，并显示正文首图的缩略图。可更换封面或修改提取的内容。摘要和文末文案均支持多行输入。
2. 选择 HTML 输出目录，留空时使用文章所在目录。点击「生成HTML」即可生成 HTML。生成 HTML 和上传微信都会创建新文件，例如 `游记.html`、`游记 (1).html`、`游记 (2).html`。窗口底部显示本次输出路径。
3. 上传前，在「公众号设置」页填写 AppID 和 AppSecret。公众号需要启用开发者接口，并将运行机器的公网 IP 加入微信后台的 IP 白名单。
4. 点击「上传到微信草稿箱」。程序按当前参数重新整理文章，处理图片并创建草稿，可直接从这一步开始上传。成功后窗口显示草稿的 `media_id`，可到公众号后台查看。

## 保存到 CSDN 草稿箱

1. 选择 Markdown 文件，检查窗口里的标题，按需勾选「添加文末文案」，再点击「保存到 CSDN 草稿箱」。编辑器使用 Markdown 正文，文首 YAML 元数据从正文中去除。公众号的作者、摘要和封面字段仅用于微信。
2. 首次使用时，在打开的浏览器窗口里登录 CSDN。登录后程序自动继续。专用浏览器配置保存在 `%LOCALAPPDATA%\WeChatOfficialPublisher\csdn-browser`，供后续复用登录状态。
3. 本地正文图片通过 CSDN 编辑器的上传组件转成线上地址。相对路径以源文件所在目录为基准，支持 JPG、JPEG、PNG、GIF、BMP 和 WebP，单张须小于 5 MB。
4. CSDN 确认后，窗口显示草稿链接。点击「打开 CSDN 草稿」会用默认浏览器访问链接，该浏览器可能需要另行登录。每次点击保存会创建一篇草稿。若提示保存结果未确认，先到 CSDN 创作中心的草稿箱核对，再决定是否重试。

此操作只创建草稿，公开发布由你在 CSDN 编辑器中操作。CSDN 草稿可以直接从 Markdown 保存，无需预先生成 HTML 或填写公众号凭据。

## 预填默认值

点击整理或上传时，窗口会将以下配置写入项目根目录的 `.env`，首次使用时自动创建。手动修改作者会更新默认作者，文章自带的署名只用于当前文章。标题、摘要和封面按篇填写。

| 配置项 | 用途 |
| --- | --- |
| WECHAT_APPID、WECHAT_APPSECRET | 公众号接口凭据，AppSecret 在窗口中遮蔽显示 |
| WECHAT_AUTHOR | 默认作者 |
| WECHAT_THUMB_MEDIA_ID | 备用的已有永久封面图片素材 ID |
| WECHAT_FOOTER_ENABLED | 是否添加文末文案，支持 true/false、yes/no、on/off 或 1/0 |
| WECHAT_FOOTER_TEXT | 文末文案内容 |

预填时优先读取项目的 `.env`，缺失的键依次从系统环境变量、工作目录和文章目录的 `.env` 补充。AppSecret 以明文保存在本机的 `.env` 中，该文件已被 Git 忽略。

## 默认规则

- 可在 Markdown 文首使用由两行 `---` 包围的 YAML 元数据，填写 `title`、`author`、`summary` 或 `description`。这些字段用于回填，不进入正文。
- 缺少 `title` 时取首个一级标题，再回退到文件名。缺少 `author` 时识别文首或一级标题后的独立「作者：姓名」署名行，再回退到默认作者。
- 正文中的第一个一级标题会从微信正文中移除，避免与草稿标题重复。
- 摘要依次取 `summary`、`description`、正文纯文本前 100 个字符。
- 默认在正文末尾添加窗口中设置的加粗文案，自动摘要仅截取正文。
- 相对图片路径以 Markdown 文件所在目录为基准。
- 本地图片和 HTTP/HTTPS 图片都会上传到微信，再替换正文中的地址。
- 封面依次选用表单指定的图片、正文第一张图片、备用封面素材 ID。
- 正文长度不在本地拦截，由微信公众号接口执行最终校验。
- 没有可用封面、图片缺失或图片上传失败时，中止上传并在窗口显示错误原因。

## 图片限制

工具不会修改原始图片或 Markdown。引用 WebP 图片时，会在内存中自动转换和压缩：不透明图片使用 JPEG，带透明通道的图片使用 PNG；如果仍超过限制，则逐步缩小尺寸。整个过程不会生成临时图片文件。

- 正文图片：JPG 或 PNG，不超过 1 MB。
- 封面图片：JPG、PNG、GIF 或 BMP，不超过 2 MB。

## 测试

离线测试使用模拟响应，不会访问微信公众号：

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

真实发布测试会在公众号草稿箱中创建草稿，应单独、显式执行。

