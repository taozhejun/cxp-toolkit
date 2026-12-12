# CX-P Toolkit · 欧姆龙 PLC 工程生成

[下载 v1.0.0 工具包](https://github.com/taozhejun/cxp-toolkit/releases/download/v1.0.0/cxp-toolkit.zip) · [全部版本](https://github.com/taozhejun/cxp-toolkit/releases) · [MIT](LICENSE)

## 支持版本与验证范围

| 项目 | 版本与范围 |
| --- | --- |
| 原厂软件 | CX-Programmer **9.73**。项目已有示例在此版本通过原生 F7 编译。 |
| PLC 机型 | CJ2M CPU35 可直接生成。CP1E、CP1H、CP2E 需使用[对应型号模板](generated/Template)。 |
| 运行环境 | Windows，64 位 Python 3.11，`dclimplode==0.0.1.0`。 |

本版通过 14 项离线单元测试。原生编译记录仅覆盖已测试的示例，其他编辑器版本和 CPU 组合需另行验证。

用 JSON 描述梯形图，生成可交给 CX-Programmer 打开、编译的 `.cxp` 工程。默认目标是 CJ2M CPU35。生成过程无需启动编辑器或加载 COM。

## 第一次运行

解压后在包含 `generate_cxp.py` 的目录打开 PowerShell。以下命令使用 64 位 Python 3.11。依赖 `dclimplode` 负责工程压缩。

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-cxp.txt
.\.venv\Scripts\python.exe generate_cxp.py --input examples/sequence_demo.json --output demo.cxp
```

打开 [顺序控制示例](examples/sequence_demo.json)，可以看到触点组合、定时器和数据传送。生成后查看三个同名文件。

| 文件 | 用途 |
| --- | --- |
| `demo.cxp` | 在 CX-Programmer 中核对 CPU、地址和梯形图 |
| `demo.source.txt` | 对比生成的工程文本 |
| `demo.validation.json` | 检查 `content_roundtrip` 是否为 true，确认封装后能读回原文 |

## 修改示例

复制 JSON，修改 `name` 和 `rungs`。下面的最小配置以一个常开触点驱动一个线圈。保存为 `contact.json`，将上面命令的输入和输出换成 `contact.json` 和 `contact.cxp`。

```json
{"name":"ContactDemo","rungs":[{"input":"0.00","output":"100.00"}]}
```

## 机型模板和功能块

```powershell
.\.venv\Scripts\python.exe generate_cxp.py --input examples/sequence_demo.json --template generated/Template/Template_CP1H-X.cxp --output cp1h.cxp
.\.venv\Scripts\python.exe generate_fb_project.py --output fb.cxp
.\.venv\Scripts\python.exe -m unittest discover
```

[机型模板](generated/Template) 包括 CP1E、CP1H 和 CP2E 的部分型号。请按实际 CPU 选择模板。功能块示例使用 `generated/FB_DEMO.cxp` 生成 BoolPass 调用。更多输入见 [examples](examples)，其中含专用功能块和 ST 接口配置，不能全部直接传给梯形图入口。

文件已存在时请换输出名。若依赖安装失败，先检查 Python 版本及架构。离线回读不验证 PLC 执行行为，交付前请用原厂软件编译并核对硬件和 I/O。


## 许可

本项目自有代码采用 [MIT 许可证](LICENSE)。第三方组件和商标归各自权利人所有。使用原厂开发环境需自行安装并取得授权。
