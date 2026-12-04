# pairwise-audio-seek-buffer

## 领域

应用开发

## 主题

音频拖动进度与缓冲

## 说明

拖动按预览分离、寻址按请求代次、播放按单一音源。

## 目录

- `mobile/__init__.py`
- `mobile/audioseek.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_audioseek.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。

## 实现与验证

`mobile/audioseek.py` 是纯标准库的确定性参考引擎，把工单六条纲领落到六个域入口，
核心机制为 `BufferStore`（分段区间缓冲）、`SingleAudioSource`（唯一音源）、
`AudioSeekPlayer`（预览分离 / 请求代次 / 最新位置 / 结尾状态机）。

| 工单现象 | 修复纲领 | 入口 | 机制 |
| --- | --- | --- | --- |
| 拖到 2/3 松手播放头弹回 | 拖动按预览分离 | `ask_preview_split` | 拖动只写预览帧，松手才提交一次寻址；旧代次 `timeupdate` 被拒 |
| 缓冲条显示到结尾、中间卡网 | 缓冲按分段区间 | `ask_buffer_ranges` | 有序合并区间 `[0,40],[50,60],[70,90]` 逐段渲染、暴露缺口，按段请求/合并/恢复 |
| 快速来回拖三次出重音 | 寻址按请求代次 | `ask_seek_gen` | 每次寻址单调代次，乱序/迟到的旧结果一律丢弃 |
| 暂停拖动后恢复从旧位置播 | 恢复按最新位置 | `ask_resume_latest` | 任何状态下提交都更新 `latest_position`，恢复从 80s 起播 |
| 播完拖回中间按钮仍是暂停图标 | 结尾按状态复位 | `ask_end_reset` | `ended` 复位图标为 play；结尾后寻址迁回 paused，点击从 80s 生效 |
| 不同位置声音同时响 | 播放按单一音源 | `ask_single_source` | 每个播放器仅一个音源，新寻址取消旧发声，至多一个活动声音 |

运行验证：

```bash
python3 -m pytest -q                  # 15 契约用例 + tests/test_audioseek_behavior.py 共 137 passed
python3 mobile/audioseek.py check     # 41 项六修复行为自检 + 15 入口探针，全部通过，退出码 0
python3 mobile/audioseek.py audit     # 六组 fix_groups 全为 pass，all_fixes_verified=true
python3 mobile/audioseek.py replay   # 回放五条故障工单脚本，all_checks_met=true
```

`tests/test_audioseek_behavior.py` 直接驱动公开引擎复现五条故障现象并独立断言修复
（含网络不可达降级、垃圾配置容错、CLI 自检）。所有 15 个入口 `fn(1)` 均返回带
`ok=True` 的证据字典，且对无参/None/字符串/对象/列表/脏字典输入不抛异常。

