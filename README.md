# huolala_power

货拉拉批量报价工具的真实网页原型验证版。当前阶段只提供命令行脚本，用来验证 Excel 识别、左侧发/收地址栏填写、推荐地址相似度选择、车型切换、`总里程` 和 `运费一口价` 读取、结果 Excel 写回和日志记录。

## 安装依赖

```powershell
python -m pip install -r requirements.txt
```

如果本机还没有 Playwright 驱动，先执行：

```powershell
python -m playwright install chromium
```

原型会优先使用系统 Edge：

```text
C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe
```

## 运行真实网页原型

```powershell
python -m huolala_power.prototype_real_run --excel "D:\codex\auto_input2.0\input\样本 - F4.xlsx" --start-row 3 --rows 10 --strategy only_blank
```

浏览器打开后，人工登录货拉拉企业版并停留在同城下单页，然后回到命令行按 Enter。脚本不会保存账号密码；网页登录态 Cookie 会保存在：

```text
%USERPROFILE%\.huolala_power\browser_profile
```

默认运行结束后不关闭浏览器，便于人工复核。需要自动关闭时加：

```powershell
--close-browser
```

## 输出

- 原 Excel 不会被覆盖。
- 结果文件生成在原 Excel 同目录，文件名为 `原文件名_货拉拉报价结果_YYYYMMDD_HHMMSS.xlsx`。
- 普通日志和 JSONL 日志生成在 `logs/`。
- 地址不一致会标黄，并写入 `地址不一致汇总` 工作表。
- 地址失败会标红，并在 `地址错误分析` 列记录原因。

## 测试

```powershell
python -m unittest discover -s tests
```

