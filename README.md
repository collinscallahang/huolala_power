# huolala_power

货拉拉批量报价工具，用于在 Windows 本机批量读取 Excel、打开货拉拉企业版同城下单页、查询总里程和运费一口价，并把结果写回 Excel 副本。

工具只查询路程和报价，不点击下一步，不下单，不保存货拉拉账号密码。

## 普通用户怎么用

1. 打开 GitHub Releases。
2. 下载 `huolala_power.exe`。
3. 把 exe 放到一个可写目录，例如桌面上的 `huolala_power` 文件夹。
4. 双击运行 `huolala_power.exe`，工具会自动打开本地页面。
5. 点击“添加 Excel”，选择待报价文件。
6. 检查字段识别和数据预览。
7. 选择复跑策略，然后点击“开始”。
8. 工具会自动打开货拉拉企业版网页；请在网页里手动登录。
9. 登录完成后回到工具页面，点击“已成功登录，继续”。
10. 工具会接管网页逐行查询报价。完成后点击“查看结果文件”打开生成的 Excel。

## 下载哪个文件

普通用户只需要下载 Release 里的：

```text
huolala_power.exe
```

不需要下载源码 zip，不需要安装 Python，也不需要使用命令行。

## Excel 要求

工具会自动识别不同版式 Excel，不要求固定列位置。必须能识别这些字段：

- `供应商名称`
- `发货地址`
- `到货地址`
- `距离`
- `车型`

车型报价列会根据 `config/vehicle_rules.csv` 里的规则匹配。只有匹配到规则并且启用的车型列才会处理。

## 运行结果

- 不覆盖原 Excel。
- 在原 Excel 所在目录生成带时间戳的结果副本。
- 尽量保留原 Excel 的样式、合并单元格、字体、边框和填充色。
- 价格写回对应车型列。
- 路程/距离每行只写一次。
- 地址相似度低于 `0.8`、地址无推荐、车型选择失败、报价读取失败等问题会写入“地址错误分析”或日志。

## 货拉拉网页规则

- 固定打开企业版同城下单页：

```text
https://bfe-epc-web-v.huolala.cn/#/order-center/same-city?from=menu
```

- 用户手动登录，工具不保存账号密码。
- 只填写左侧货运路线里的发货/收货地址栏。
- 不点击右侧“地址识别”。
- 保持默认用车时间和快车。
- 不点击下一步，不下单。
- 运行结束后默认不关闭货拉拉网页，方便人工复核。

## 暂停和停止

- “暂停”是临时中止当前批量流程。
- 点击“继续”后会从当前任务继续跑。
- “停止”是终止整个任务，停止后需要重新点击“开始”。

## 本机生成的目录

exe 同目录下会生成这些运行数据：

- `uploads/`：上传的 Excel 和结果副本。
- `logs/`：运行日志。
- `.runtime/`：浏览器运行配置。

这些目录可以在确认不需要历史结果后手动删除。

## 开发运行

安装依赖：

```powershell
python -m pip install -r requirements.txt
python -m playwright install chromium
```

启动本地网页工具：

```powershell
python -m huolala_power.local_app
```

只启动 Web 服务：

```powershell
python -m huolala_power.web_server --host 127.0.0.1 --port 8766
```

运行测试：

```powershell
python -m unittest discover -s tests -q
```

## 打包 exe

项目使用 PyInstaller 打包单文件 exe。推荐命令：

```powershell
python -m PyInstaller --noconfirm --clean --onefile --name huolala_power --distpath release_single --workpath build_single --specpath build_single --runtime-tmpdir . --add-data "huolala_power/web;huolala_power/web" --add-data "config;config" --collect-all playwright --hidden-import greenlet huolala_power/local_app.py
```

生成文件：

```text
release_single/huolala_power.exe
```

发布到 GitHub Release 时，只上传这个 exe 给普通用户下载即可。
