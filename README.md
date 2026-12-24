# SlotSentinel 挂号助手

在 Windows 上辅助操作上海市徐汇区口腔医院的电脑微信挂号页。助手从微信里读取当前科室的医生或门诊，按首选和备选日期寻找可预约项。跳到时间选择页后，由你选择时段并确认预约。

## 启动

在项目目录使用 PowerShell。当前工作区已经准备了 `.venv`，可以直接启动。

```powershell
.\.venv\Scripts\python.exe main.py
```

如果换了电脑或 `.venv` 不在，可以用 Python 3.10 或更新版本重新安装。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

## 使用

1. 在电脑微信从公众号进入目标科室的「选择医生」页。点助手里的「读取医生」。普通门诊可能会显示「牙周科门诊」这样的门诊条目。
2. 选中医生或门诊，再点「打开医生日期页」。也可以直接在微信中进入目标预约对象的「选择就诊日期」页。
3. 在助手输入首选日期和可选的备选日期，格式为 `YYYY-MM-DD`。点「开始查号」，并核对微信里显示的预约对象。
4. 助手会读取当前日期页。找到可预约项后，打开该日期的预约入口并提示你接手。若你切换医生或重新进入日期页，核对预约对象后再点「开始查号」。

查号读取微信页面当前可见的日期行。如果目标日期在列表下方，请在微信内滚动到该日期。系统的放号更新方式仍待实测，需要时请在微信手动更新页面。

## 只读检查

在微信医生页或日期页运行以下命令，查看识别结果。

```powershell
.\.venv\Scripts\python.exe main.py --probe
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
```
