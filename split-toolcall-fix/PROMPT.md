# Agent 提示词：让补丁适配新版 PI-Desktop

当 `fix-split-toolcalls.py` 提示找不到补丁位置时（通常是 PI-Desktop 升级后压缩代码发生了变化），把下面的提示词交给一个能读写文件、能执行命令的编程 agent。

注意：不要在未打补丁的 PI-Desktop 里、用受影响的 Gemini 服务商来执行这段提示词，否则这个 agent 自己的工具调用也会以同样的方式失败。请换用其他模型或其他工具。

---

```text
任务：修补 PI-Desktop（Electron 应用，除非另有说明，安装在 /opt/PI-Desktop），使上游中转拼错的工具调用在 PI 执行之前得到修复。

## 背景（已完成诊断，无需重新排查）
- 服务商使用 OpenAI Responses API 类型，并开启流式输出。
- 缺陷 A：中转把一次函数调用拆成两条相邻的 function_call 输出项：
  1. name = 真实工具名（如 "Read"），arguments = "{}"
  2. name = "tool"（或为空），arguments = 真实参数（如 {"path":"docs/a.md"}）
  PI-Desktop 会执行这两条，结果都失败。
- 缺陷 B：对同一工具的多个并行调用只以「一条」输出项到达，其参数是多个首尾相接的 JSON 对象
  （{"path":"a",...}{"path":"b",...}）。PI 解析失败，把 arguments 设为 {}，并把原始文本存进该调用的
  `argumentsError` 字段，位于 "Received arguments:" 这一行之后。
- 不要修改服务商配置，也不要另加中转。只修补 PI 的流解析器。

## 步骤
1. 在 <安装目录>/resources/agent-runtime/chunks/*.js 中，找到定义 OpenAI Responses 流解析器的文件：
   它包含 "OpenAI Responses stream ended before a terminal response event"，并有一个遍历流事件的
   `for await` 循环。其他 chunk 可能只是重新导出它，请修补真正定义它的那个文件。
2. 在该文件中找到处理 "response.completed" / "response.incomplete" 的收尾函数。它会设置 usage 和
   stopReason，并包含类似这样的表达式：
   `<msg>.content.some(h=>h.type==="toolCall")&&<msg>.stopReason==="stop"&&(<msg>.stopReason="toolUse")`。
   变量名经过压缩，请找出保存助手消息的那个变量。
3. 把 fix-split-toolcalls.py 中 MERGE_SOURCE 所含的 JavaScript 追加到该文件「末尾」（函数声明会被提升；
   保持 ES 模块的 import 位于最前）。它定义了 __piMergeSplitToolCalls：先把拼接的参数（缺陷 B）按 JSON
   对象拆成多条调用，再合并被拆开的调用对（缺陷 A）。
4. 在第 2 步那个 `.content.some(...)` 表达式之前紧挨着插入 `__piMergeSplitToolCalls(<msg>.content),`，
   确保修复在流结束之后、工具执行之前运行。
5. 写入前把原文件备份为 `<文件>.orig`。如果文件中已包含当前版本的标记（见脚本中的 MARKER），
   报告「已打过补丁」并停止。
6. 更新 fix-split-toolcalls.py 中的 ANCHOR 正则表达式，使脚本能处理新版本，并保证 --check 和 --revert
   仍然可用。

## 安全规则
- 先在 agent-runtime 目录的「副本」上开发和测试，副本通过后才能改动真实的安装目录。
- 写入 /opt 需要 root 权限。绝不要自己输入密码，而是给用户一条确切的命令让其自行执行。
- 不要读取、打印或保存任何 API 密钥或机密信息。不要修改 PI 的数据库或 secrets 目录。
- 不要重启 PI-Desktop，那会中断正在运行的会话。请提醒用户自行重启。

## 必须完成的验证
- `node --check <文件>` 通过，且模块可以被 import。
- 用本仓库的 test/e2e.mjs 对副本进行测试：
  - 打补丁前加 `--expect-unpatched`：全部用例通过（问题已复现）；
  - 打补丁后不加该参数：全部用例通过（问题已修复，正常调用保持不变）。
- `--revert` 还原出的文件与原文件完全一致（用 `cmp` 校验）。

## 最终报告
说明修补了哪个文件、具体 diff、打补丁前后的测试结果、打补丁/查看状态/回滚的命令，提醒用户重启 PI-Desktop，
并列出未能验证的部分（例如尚未用真实模型跑过实际会话）。
```
