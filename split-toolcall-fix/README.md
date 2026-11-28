# split-toolcall-fix

修复 PI-Desktop 通过 OpenAI 兼容中转调用 Gemini 时工具调用失败的问题。这类中转会把流式返回的函数调用拼装错误：要么把一次调用拆成两条，要么把多个并行调用拼成一条。

## 现象

使用受影响的服务商时，会话中的大部分工具调用都会失败，常见两种情况。

**调用成对失败**（缺陷 A）：

```
Read                                   Failed   Invalid arguments for Read: `path` is required
Used tools/art/extract_map.py          Failed   Tool tool not found
```

**模型想并行调用同一个工具多次时，只出现一条失败的调用**（缺陷 B），例如同时写两个文件：

```
Wrote                                  Failed   Invalid arguments for tool "Write":
                                                Unexpected non-whitespace character after JSON at position 8909
```

在一个真实会话中，Gemini 模型发起的 372 次工具调用里有 344 次（92%）以上述方式失败；同一会话、同一台机器上的 GPT 模型则完全正常。

## 根本原因

问题出在中转，而不是 Gemini，也不是 PI-Desktop。Gemini 在流式输出时，会把函数调用的名称和参数分成不同的数据块发送，受影响的中转没能正确地把它们重新拼装起来。

**缺陷 A：一次调用被拆成两条。** 每个数据块都被当成一次独立的函数调用发出：

| # | `name` | `arguments` | 在 PI 中的结果 |
|---|---|---|---|
| 1 | `Read` | `{}` | 不带路径执行 `Read`，参数校验失败 |
| 2 | `tool`（有时为空） | `{"path": "docs/a.md"}` | 失败，因为不存在名为 `tool` 的工具 |

**缺陷 B：多个并行调用被拼成一条。** 模型在同一轮中多次调用同一个工具时，中转只发出一条函数调用，其参数是几个 JSON 对象首尾相接：

```
name: "Write"
arguments: {"path": "a.py", "content": "..."}{"path": "b.py", "content": "..."}
```

这不是合法的 JSON，PI 因此拒绝该调用，两个文件都不会被写入。

**两种缺陷同时出现。** 中转有时会先发出无参数的 `Read {}`，再发出一条名为 `tool`、参数为多个 JSON 对象首尾相接的调用。此时拆出来的每一条调用都应归属 `Read`。

以上行为已脱离 PI-Desktop、直接请求中转复现：

| 中转接口 | 非流式 | 流式 |
|---|---|---|
| `/v1/responses` | 错误：缺陷 B | 错误：缺陷 A，有时出现缺陷 B |
| `/v1/chat/completions` | 未测试 | 错误：缺陷 A |
| `/v1/messages`（Anthropic 格式） | 正常 | 错误：缺陷 A |
| `/v1beta/models/...:generateContent`（Gemini 格式） | 正常 | 错误：缺陷 A |

所有流式接口都受影响，因此在 PI-Desktop 里切换服务商的 API 类型并不能解决问题。

## 修复方式

脚本在 PI-Desktop 的 OpenAI Responses 流解析器（`resources/agent-runtime/chunks/<hash>.js`）中加入一个修复步骤。该步骤在响应接收完毕后、PI 决定执行哪些工具之前运行，分两遍修正助手消息：

1. **拆分拼接的参数（缺陷 B）。** 如果某个工具调用的参数解析失败，且原始文本是两个或以上首尾相接的完整 JSON 对象，就把这条调用替换为每个对象各一条调用，工具名保持不变。第一条沿用原 id，其余使用派生 id（`<id>_part1`……）。拆分时会正确识别 JSON 字符串，文件内容中的花括号和引号不会造成误判。
2. **合并被拆开的调用（缺陷 A）。** 一条有真实名称但**没有**参数的工具调用，如果紧跟着一条名为 `tool`（或名称为空）且**带有**参数的调用，就合并为一条：名称取前者，参数取后者。

两种缺陷同时出现时，第 1 遍从 `tool` 调用中拆出的所有调用，在第 2 遍合并时都会取得前一条调用的名称。

其他内容原样保留，包括本就不需要参数的正常调用，以及因其他原因导致参数非法的调用。服务商配置、API 密钥和网络请求均不受影响。

## 环境要求

- 在 Linux 上安装的 PI-Desktop（默认路径 `/opt/PI-Desktop`）。其他平台配合 `--dir` 理论上可用，但未经测试。
- Python 3.8 及以上。
- Node.js 18 及以上，仅运行测试时需要。
- 受影响的服务商需使用 **OpenAI Responses** API 类型。补丁只覆盖该解析器，请保持服务商使用 `/v1/responses`。

## 使用方法

打补丁（写入 `/opt` 需要 root 权限）：

```bash
sudo python3 fix-split-toolcalls.py
```

然后彻底退出并重新打开 PI-Desktop。

查看状态：

```bash
python3 fix-split-toolcalls.py --check
```

回滚到原始文件：

```bash
sudo python3 fix-split-toolcalls.py --revert
```

如果 PI-Desktop 不在默认路径，在任意命令后加上 `--dir /path/to/PI-Desktop`。

### 从旧版补丁升级

重新执行打补丁命令即可。脚本会识别旧版补丁，先从 `.orig` 备份还原，再应用当前版本。升级之前，`--check` 会显示 `older patch, re-run to upgrade`。

### 升级 PI-Desktop 之后

升级会覆盖已打补丁的文件，请重新执行打补丁命令。如果新版本改动了脚本要查找的代码，脚本会提示找不到补丁位置，且不做任何修改。这种情况下，请参考 [PROMPT.md](PROMPT.md)，借助编程 agent 让补丁适配新版本。

## 测试

`test/e2e.mjs` 会加载 PI-Desktop 自带的解析器，向其输入模拟中转输出的数据流，不会访问任何网络服务。

```bash
# 在未打补丁的安装上，确认能复现问题：
node test/e2e.mjs /opt/PI-Desktop/resources/agent-runtime/chunks --expect-unpatched

# 打补丁之后，确认问题已修复：
node test/e2e.mjs /opt/PI-Desktop/resources/agent-runtime/chunks
```

打补丁后的预期输出：

```
PASS  split stream, one call
      got:  [["Read",{"path":"docs/a.md"}]]
PASS  split stream, two parallel calls
      got:  [["Read",{"path":"docs/a.md"}],["Bash",{"command":"ls"}]]
PASS  concatenated arguments, two parallel calls
      got:  [["Write",{"path":"a.py","content":"x"}],["Write",{"path":"b.py","content":"y"}]]
PASS  concatenated arguments with braces and quotes inside strings
      got:  [...]
PASS  split and concatenated at once, three parallel calls
      got:  [["Read",{"path":"a.gd","limit":150}],["Read",{"path":"b.gd"}],["Read",{"path":"c.py","offset":120}]]
PASS  normal stream, including a call without arguments
      got:  [["Read",{"path":"x"}],["TodoWrite",{}],["Glob",{"pattern":"*"}]]

all cases passed
```

最后，重启 PI-Desktop，用 Gemini 模型新建一个会话，让它读取一个文件、再同时写入两个文件。`Read` 和 `Write` 调用都不应再失败。

## 局限

- 只修补了 OpenAI Responses 解析器，Chat Completions、Anthropic 和 Gemini 这几种 API 类型未做处理。
- 修复依赖上文描述的中转输出形态。如果某个中转以其他方式拼错调用，本补丁无法识别。
- 拆分拼接参数后生成的调用带有中转从未签发过的派生 id。在实测的中转上，后续多轮对话均正常接受这些 id；但更严格的中转仍有可能在下一轮拒绝它们。
- 如果真有一个名字就叫 `tool` 的工具，会受到合并逻辑的影响。PI-Desktop 自带的工具中没有这个名字。
- 流式界面在执行合并后的调用之前，可能会短暂显示被拆开的两半。

## 验证过程

- 通过直接请求中转，复现了拆分调用的行为（见上表）。
- 在 PI-Desktop 0.23.0 上运行 `test/e2e.mjs`：未打补丁的解析器能复现两种缺陷，打补丁后的解析器输出正确的调用，格式正常的调用保持不变。
- 从 PI-Desktop 会话中截取的真实失败参数（两个并行的 `Write` 调用，约 11 KB 的 Python 源码）被正确拆分成原本意图的两次调用，内容完整。
- `--revert` 能还原出与原始文件逐字节一致的副本。
- 两种缺陷同时出现的情况来自真实会话：一次 `Read {}` 之后紧跟一条带 3–5 个拼接参数的 `tool` 调用。旧版补丁只修好了第一条，其余仍报 `Tool tool not found`；当前版本的测试用例复现了该场景，旧版失败、新版通过。
- 在真实的 PI-Desktop 会话中实测（重启后，Gemini 模型共发起 28 次工具调用）：
  - 27 次成功；唯一一次失败是命令本身出错（Python 导入路径问题），与中转无关，模型在下一轮已自行修正。
  - 不再出现 `path is required` 或 `Tool tool not found` 之类的错误。
  - 有两次并行调用被中转拼接成一条：一次 4 个 `Read`、一次 2 个 `Read`。补丁将其拆回原本的多次调用（`…_part1`、`…_part2`、`…_part3`），全部执行成功。
  - 带派生 id 的调用之后，会话又继续进行了多轮，所有调用均正常，说明中转接受了这些 id。
