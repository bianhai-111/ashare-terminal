# Contributing to AShare Terminal

欢迎提交 Issue、Bug 反馈与 Pull Request！在动手修改之前，请先花 1 分钟了解项目的核心原则与开发规范。

## 核心红线（必须遵守）

1. **绝不伪造离线假行情**：接口超时或查无此股时必须诚实报错或展示 `N/A`，禁止生成模拟 K 线或虚构财务数据。
2. **A 股合规红线**：本项目定位为开源金融数据可视化与量化回测防偏教学工具，**禁止**引入个股推荐、胜率承诺、买卖点预测文案或引导下单按钮。
3. **零外部 CDN & 零 XSS**：`web_ui/index.html` 必须保持单文件自包含、零外部脚本依赖，且**严禁使用 `.innerHTML` / `insertAdjacentHTML`**，统一通过 `h()` / `setChildren()` 安全 DOM 构造器渲染数据。
4. **本地闭环回测严谨性**：所有回测改动均须保持次日开盘成交（0 未来函数）、严格整手（A 股 100 股）、真实手续费/过户费/印花税及样本外闭卷划分。

## 本地开发与自测

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e ".[dev]"

# 运行核心单元测试与安全/数学回归套件
.venv/bin/pytest -v

# 启动本地 Web 工作台手测
.venv/bin/ashare-terminal --web --port 8765
```

## 提交 Pull Request 清单

- [ ] 新增或修改的量化/财报/API 逻辑附带对应的 `tests/test_core.py` 单元测试
- [ ] `.venv/bin/pytest -v` 全部通过，无新增告警
- [ ] 前端修改经 `node --check` 校验，确认 `0` 处 `.innerHTML` 写入
- [ ] 提交说明清晰标注改动动机与复现/验证步骤
