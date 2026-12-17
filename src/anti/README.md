# 反检测方案（行为拟人化）

## 检测面诊断

ok-ww 是**纯图像识别 + Windows 输入模拟**，无内存读写、无文件修改、无封包收发。
因此反作弊能抓的只有**输入行为特征**和**账号运营时间规律**两类信号，碰不到进程内存层。
这决定了最优解不是注入/内存对抗（那反而会引入真正的风险），而是**把确定性的机器行为改造成人类统计分布**。

现有代码里高风险的确定性特征：

| 特征 | 代码位置 | 检测信号 |
| --- | --- | --- |
| 固定 `after_sleep=1/0.5/0.2` | 全 `src/task/`、`src/char/` | 操作间隔方差≈0，最强的机器指纹 |
| 固定坐标 `click_relative(0.94, 0.33)` | `BaseWWTask.py` 及各任务 | 每次命中同一像素，人类做不到 |
| `down_time` 恒定 0.01/0.2 | `BaseWWTask.click` | 按键时长无分布 |
| 后台 `PostMessage` 输入 | Mon-script 输入后端 | 光标瞬移、无移动轨迹、无悬停 |
| 整点启动、任务间零停顿 | `main.py`、`MultiAccountDailyTask.run` | 日级周期性 + 多账号秒切 |

## 四层对策

### 第 1 层：微观输入拟人化（`humanize.py`）

在**唯一汇聚点** `BaseWWTask.click` / `send_key` 一次性包装，全项目自动生效，不改业务文件：

- **延时**：`after_sleep` → `base × U(1-r, 1+r) + 对数正态反应时间 + 7% 概率走神`。
  实测 `delay(1.0)` 均值 1.20s、标准差 0.258s、范围 0.76–2.29s（原来是恒定 1.0）。
- **坐标**：高斯抖动 σ=2.2px、硬截断 ±6px。半径小于按钮容差，不影响命中率。
- **按下时长**：`down_time × U(1-r, 1+r) + 随机补偿`，截断 0.025–0.30s。
- **轨迹**（可选）：前台真实输入时沿二次贝塞尔曲线分步移动，带过冲回拉。
  后台 `PostMessage` 模式游戏收不到物理光标移动，**不要开这个开关**，属于无效特征。

### 第 2 层：会话宏观节奏（`session.py`）

- **启动错峰**：默认 15–180s 随机延迟，打散"每天同一秒登录"。
- **账号间隔**：`between_accounts()`，默认 0.4–2.2s + 4% 概率 4–15s 长停顿。
- **强制休息**：`checkpoint()`，连续运行超 55 分钟插入 3–9 分钟休息。
- 所有等待响应 `stop_event`，点 UI 停止键可即时打断，不会卡死退出。

### 第 3 层：输入后端选择

优先级：**前台真实输入（SendInput/Pynput） > 后台 PostMessage**。

- 真实输入带物理光标移动 + 悬停停留，天然更接近人类；
- 后台模式虽然没有轨迹，但优势是最小化/遮挡可运行。若必须用后台，**不要开轨迹拟人化**（无效），
  把权重全部放在延时和坐标抖动上；
- 登录按钮依赖真实鼠标悬停的场景，参考 `Mon-script` 现有做法：先把真光标移到位置、等 0.2s、再发后台点击。

### 第 4 层：运营侧

- 多账号不要固定顺序、固定间隔轮转，用 `between_accounts()` 打散；
- 单账号每日任务跑完即停，不要 24h 挂循环；
- 同一 IP 下多账号密集登录是强关联信号，控制并发数量。

## 接入步骤（3 处改动）

### 1. `config.py` — 注册配置组

项目全局配置用 `ConfigOption` 对象定义（`from ok import ConfigOption`）。
在 `monthly_card_config_option` 定义之后追加：

```python
humanize_config_option = ConfigOption('Humanize Config', {
    'Enabled': True,
    'Delay Jitter': 0.35,
    'Coordinate Jitter Px': 2.2,
    'Startup Jitter Max S': 180,
    'Max Continuous Minutes': 55,
}, description='行为拟人化：随机化操作延时/坐标/会话节奏，降低被检测概率',
    config_description={
        'Enabled': '总开关，关闭后所有拟人化不生效',
        'Delay Jitter': '操作延时相对抖动比例，0.35 表示 ±35%',
        'Coordinate Jitter Px': '点击坐标高斯抖动标准差，建议不超过 8px',
        'Startup Jitter Max S': '启动错峰最大秒数',
        'Max Continuous Minutes': '连续运行超过该分钟数后强制插入休息',
    }, show_at_tab=True)
```

然后把 `'global_configs': [...]` 改为：

```python
'global_configs': [basic_config_option, key_config_option, char_config_option,
                   monthly_card_config_option, humanize_config_option],
```

### 2. `main.py` — 安装包装（核心，必须）

"安装"必须在任务第一次点击之前完成。`ok.start()` 会加载全局配置并构建任务，
因此最稳妥的做法是直接在 `BaseWWTask` 类体加载后、通过模块导入安装——
放在 `main.py` 顶部 import 阶段即可（类定义此时已可用）：

```python
from src.anti.humanize import HumanizeConfig, install_humanizer
from src.anti.session import install_pacer

if __name__ == '__main__':
    from config import config
    from ok import OK

    # 全局配置在 OK(config) 构造后才可读；用默认值安装，
    # 需要自定义参数时在 config.py 里改 Humanize Config 的默认值即可。
    humanize_cfg = HumanizeConfig.from_dict({
        'delay': {'jitter_ratio': 0.35},
        'coordinate': {'sigma_px': 2.2},
        'session': {'startup_jitter_max_s': 180, 'max_continuous_minutes': 55},
    })
    install_humanizer(humanize_cfg)   # 包装 BaseWWTask.click / send_key，全局生效
    install_pacer(humanize_cfg)

    config = config
    ok = OK(config)
    ok.start()
```

> 若希望从 UI 配置实时读取，可在 `BaseWWTask.__init__` 里调用一次
> `install_humanizer(HumanizeConfig.from_dict(self.get_global_config('Humanize Config')))`，
> 包装函数幂等，重复调用不会嵌套。

**启动错峰的正确调用位置**：`before_start()` 是阻塞等待，不要放在 UI 主线程。
应放进实际执行任务的线程——例如在 `WWOneTimeTask.run()` / `DailyTask.run()` 的开头调用
（这些 `run()` 已在非 UI 线程执行）：

```python
# src/task/WWOneTimeTask.py 的 run() 开头
def run(self):
    from src.anti.session import get_pacer
    pacer = get_pacer()
    pacer.reset_stop()
    if hasattr(self, 'stop_event'):
        pacer.set_stop_event(self.stop_event)
    pacer.before_start()          # 任务启动前随机错峰
    # ... 原有逻辑
```

这样界面仍然即时响应，停止按钮可通过 `stop_event` 打断等待。

### 3. `src/task/MultiAccountDailyTask.py` — 多账号间隔

在 `run()` 的账号循环里插入停顿（第 133–139 行）：

```python
        while next_account := self._select_and_login_account():
            self.info_set('Completed', self.done_set)
            self.run_task_by_class(DailyTask)
            self._mark_done(next_account)
            self.ensure_main(time_out=100)
            self._switch_to_login()
            # ↓ 新增：账号之间的随机停顿，打散秒切号特征
            from src.anti.session import get_pacer
            get_pacer().between_accounts()
```

## 自测与验证

```powershell
# 拟人化分布单测（不依赖 ok 框架 / 不连接游戏）
.\.venv\Scripts\python.exe src\anti\humanize.py

# 已有回归测试确保没破坏任务逻辑
.\.venv\Scripts\python.exe -m unittest discover -s tests
```

自测输出示例（已通过）：

```
humanize self-test: PASS
  delay(1.0)  mean=1.201s stdev=0.258s range=[0.758, 2.287]
  coord stdev x=2.14px y=2.13px
  down_time(0.2) mean=0.209s range=[0.112, 0.300]
  wrapped click sample=(643, 363, 1.316, 0.241)
  wrapped key   sample=('w', 1.056)
```

## 回滚

`humanize.py` 提供 `uninstall_humanizer()`，可恢复原始方法。
紧急情况下把 config 里的 `Enabled` 设为 `False` 即可全局关闭，无需改代码。

## 已知限制

1. **拟人化只能降低统计可检测性，无法改变"这是自动化脚本"的本质。**
   它对抗的是基于方差/周期性的行为聚类，对抗不了设备指纹、账号关联、人工举报。
2. **坐标抖动半径（±6px）已按按钮容差设定**，调大会降低点击命中率，建议不超过 8px。
3. **轨迹拟人化仅对前台真实输入有效**，后台 PostMessage 模式请保持 `enabled: false`。
4. 延时抖动会拉长单次任务耗时（实测 `after_sleep=1` 的操作平均多 0.2s），
   对超时敏感的任务（如 `time_out` 边界）需适当放宽超时值。
5. 战斗连招对时序敏感，若发现战斗任务受影响，可在 `HumanizeConfig` 里对 `src/char/`
   路径单独降低 `delay.jitter_ratio`（例如 0.15），当前实现是全局统一抖动。
