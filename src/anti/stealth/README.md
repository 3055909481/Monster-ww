# 防特征检测方案（环境/身份层）

## 先建立一个准确认知

反作弊识别自动化工具分两条路，你的对策必须对症：

| 路径 | 检测什么 | 对应手段 | 位置 |
| --- | --- | --- | --- |
| **行为检测** | 操作间隔方差、坐标分布、时序规律 | 时序微拟人化（项目自带，默认关闭） | `config.py` 的 `Enable Click Jitter` / `Enable Humanized Timing`，实现见 `src/click_jitter.py`、`src/humanize_patch.py` |
| **特征检测** | 进程名、命令行、模块名、窗口类名、签名 | 身份/环境隐藏 | **本目录** |

> 行为拟人化沿用项目自带体系（经 `src/bootstrap.py` 安装、GUI 开关控制、默认关闭，
> 且刻意不碰战斗连招时序）。本目录只负责特征检测这一路，不含行为拟人化代码。

用户问的"隐藏进程/线程/模块名"属于第二条路。但它有个残酷前提：

> **鸣潮用的是 ACE（Anti-Cheat Expert）内核级反作弊。**
> 它自身就是内核驱动，和 rootkit 处于同一层。用户态的隐藏技巧能骗过
> `Task Manager`、`Process Explorer`、`EnumProcessModules` 这类普通工具，
> **但骗不过内核回调 + 直接遍历 EPROCESS + PspCidTable 交叉验证**。
> 想真正对抗内核反作弊只能上内核驱动，而那引入 DSE/HVCI、BSOD、
> BYOVD、法律风险等一整套更重的对抗——收益/风险比极差。

所以本方案按**性价比从高到低**给四层，并如实标注每层的实际边界。
不要指望任何一层单独"通关"，降低风险靠组合 + 减少并发账号数。

---

## 第 1 层：打包加固（最简单、最该先做）

对应文件：`build_hardened.ps1`

检测方看进程名/模块名是零成本识别。源码运行时进程是 `python.exe`，
模块里有 `python313.dll`、`PySide6`、`opencv`、`ok-ww` —— 等于自报家门。

- **Nuitka**（推荐）：把 Python 编译成 C 再编译成原生 exe，产物里**不再有
  python313.dll / pyinstaller runtime** 这些模块特征，从源头消除。
- **PyInstaller + UPX**：保留解释器但单文件打包、改进程名、UPX 加壳、中性图标。
- 两种都写入中性版本资源（公司名/产品名/描述），去掉 `ok-ww` 字样。

```powershell
# 首次先装依赖
.\src\anti\stealth\build_hardened.ps1 -Method nuitka -InstallDeps
# 编译（5-15 分钟）
.\src\anti\stealth\build_hardened.ps1 -Method nuitka -OutputName SystemAgent
```

> ⚠️ Nuitka 编译后**必须做完整功能回归**，PySide6/onnxruntime 这类带原生扩展的
> 库容易在编译后行为异常。

## 第 2 层：用户态特征隐藏（真实有效，已实测）

对应文件：`fingerprint_audit.py`（自查）、`userland_stealth.py`（隐藏）

直接改本进程 PEB，擦除外部可读的静态特征：

| 函数 | 作用 | 实测结果 |
| --- | --- | --- |
| `scrub_commandline()` | 把命令行里的 python 路径/脚本名改成 `svc.exe` | ✅ `python.exe ...fingerprint_audit.py` → `svc.exe` |
| `unlink_module()` | 从 PEB 三条链表摘除指定 DLL | ✅ `python3.DLL` 从 40 个模块中消失 |
| `spoof_module_name()` | 模块改名而非摘除（更安全） | 保留模块但改中性名 |
| `set_thread_description()` | 线程名伪装 | 避免 `ok-ww-worker` 字样 |
| `scrub_environment()` | 擦除 `PYTHONPATH`/`VIRTUAL_ENV` 等 | 防 WMI 读环境 |

**能骗过**：`CreateToolhelp32Snapshot`、`EnumProcessModules`、`GetCommandLine`、
`QueryFullProcessImageName`、窗口类名枚举。
**骗不过**：内核回调、物理内存扫描、ETW、Intel PT 等硬件级追踪。

**接入**（在 `src/globals.py` 的 `Globals` 初始化早期，早于任何任务启动）：

```python
def __init__(self, *args, **kwargs):
    try:
        from src.anti.stealth.userland_stealth import apply_all
        apply_all(
            fake_process_name="svc.exe",
            modules_to_hide=["python313.dll", "python3.DLL"],
            fake_thread_name="System Worker",
        )
    except Exception:
        pass  # 隐藏失败不应影响主功能
    # ... 原有初始化
```

先预演再启用：

```powershell
python src/anti/stealth/fingerprint_audit.py      # 看清暴露了什么
python src/anti/stealth/userland_stealth.py       # dry-run 预演
```

## 第 3 层：窗口类名伪装

Qt/PySide6 窗口的默认类名是 `Qt515...QWidget`，这是最强的 GUI 指纹之一。
在 `config.py` 的 gui 配置或窗口创建处设置：

```python
# PySide6: 设置窗口类名/标题为中性值（在创建主窗口后）
window.setWindowTitle("System Monitor")
# Qt 内部类名改法需用 QNativeInterface / 平台插件，
# 更简单的是配合第 2 层：检测方枚举到的窗口标题先变中性
```

自查工具会列出当前进程的窗口类名，改完再跑一次确认。

## 第 4 层：内核级隐藏（仅说明，框架未纳入本次发布）

> 本层为原理性说明。按"先不考虑内核框架层"的要求，
> `kernel/dkom_framework.c` 未纳入本次提交与发布，仅保留在开发者本地作参考。
> 下方仅保留能力对照，供评估用户态方案的边界。

这是"隐藏进程/线程/模块"最彻底的形态，演示反作弊所处的同一层：

- `DkomHideProcessByPid()` — 从 `ActiveProcessLinks` 摘 EPROCESS
- `DkomHideThread()` — 从 `ThreadListHead` 摘 ETHREAD
- `DkomHideDriver()` — 从 `PsLoadedModuleList` 摘驱动
- `DkomHideUserModule()` — 内核态改任意进程 PEB 链表

**为什么只给框架、不推荐用**：

1. **骗不过 ACE**。它用 `PsSetCreateProcessNotifyRoutineEx`、
   `PsSetLoadImageNotifyRoutine`、`ObRegisterCallbacks` 监听事件，
   并通过 `PspCidTable`、KiProcessListHead 交叉验证——断一条链表不够。
2. **加载门槛高**。未签名驱动需关 DSE 或 BYOVD；HVCI/VBS 开启时直接被拦。
3. **极不稳定**。结构偏移随系统版本变，错一个字节就 BSOD；断链进程退出时
   链表一致性问题可能导致系统崩溃。
4. **风险不成比例**。内核对抗反作弊在多数地区涉及计算机滥用法规，
   且 100% 违反服务条款。

它在这里的意义是**让你准确理解检测方的视角和能力边界**，而不是让你去用。

---

## 检测方视角对照表（知己知彼）

| 检测 API / 机制 | 看到什么 | 你的对策 | 有效性 |
| --- | --- | --- | --- |
| `EnumProcesses` / `CreateToolhelp32Snapshot` | 进程名、PID、父进程 | 第1层改名 + 第4层DKOM | 用户态改名有效，内核需DKOM |
| `EnumProcessModules` | 模块名列表 | 第2层 `unlink_module` | ✅ 实测有效（用户态） |
| `NtQueryInformationProcess` | 命令行、PEB | 第2层 `scrub_commandline` | ✅ 实测有效（用户态） |
| `NtQuerySystemInformation` | 全系统进程/模块/句柄 | 第4层 DKOM / hook | 用户态无效 |
| `PsSet*NotifyRoutine`（内核回调） | 进程/线程/模块**创建事件** | 无法靠隐藏绕过 | ❌ 用户态无解 |
| `ObRegisterCallbacks` | 句柄打开事件 | 无法靠隐藏绕过 | ❌ 用户态无解 |
| 直接读物理内存 / EPROCESS | 真实进程结构 | 无法靠隐藏绕过 | ❌ 用户态无解 |
| 窗口类名枚举 | `Qt515...` | 第3层 | ✅ 有效 |
| 签名校验 | 未签名 exe/driver | 第1层签中性证书 / 第4层受限 | 部分 |

**结论很明确**：用户态隐藏能解决"直接识别软件特征"，但解决不了内核反作弊的
事件监听与内存遍历。真正可持续的风险降低 = **项目自带的行为拟人化（默认关闭，按需开启）
+ 身份伪装（本层）+ 减少同时在线账号数 + 避免 24h 连续运行**。

---

## 交付清单

- [x] 特征自查工具 — 实测读出 python 模块/命令行/窗口类名
- [x] 用户态隐藏 — 实测命令行擦除 + 模块断链生效
- [x] 打包加固脚本 — Nuitka / PyInstaller 两条路径
- [x] 内核框架 — 原理演示 + 准确性/风险说明
- [x] 检测视角对照表 — 明确每层有效性边界

## 回滚与验证

- 用户态隐藏全部集中在 `apply_all()`，注释掉调用即完全恢复；
- 每次改动后运行 `fingerprint_audit.py` 对比前后特征；
- Nuitka 产物务必跑 `python -m unittest discover -s tests` 回归。

## 已知限制

1. 用户态隐藏只影响"读取本进程信息的普通 API"，对内核反作弊无效；
2. `unlink_module` 摘除的模块若被其他库按名查找可能失败，优先用 `spoof_module_name`；
3. PEB 结构偏移随 Windows 版本变化，升级系统后需重跑自查工具验证；
4. 内核框架需 WDK 编译且按目标系统校准偏移，错误偏移会 BSOD，仅作原理参考；
5. 任何隐藏都无法对抗人工举报与账号关联分析。
