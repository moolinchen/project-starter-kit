# 可选质量检查 / Optional quality gates

默认不启用；`management/quality.json` 存在即为启用。只用于代码或游戏工程，其他任务跳过，原有状态校验不变。runner 不是沙箱：命令能执行任意本地代码，所以必须由人批准。

## 命令（项目根目录）

```sh
python3 management/cli.py quality init [--dry-run]   # 按 30-work 里已有的脚本生成草稿，不覆盖
python3 management/cli.py quality verify             # 只看计划，不执行
python3 management/cli.py quality approve            # 由人在终端输入 yes，批准当前全部命令
python3 management/cli.py quality run verify         # 执行 quick → verify；release 同理
```

退出码：0 已执行且通过；1 失败、超时或程序不可用；2 配置错误、未启用或缺少所需等级；3 只出了计划、需要批准或已取消。结果中的 `next` 给出下一步。

## 文件

| 文件 | Git | 内容 |
|---|---|---|
| `management/quality.json` | 提交 | 共享步骤，所有人和 AI 共用 |
| `management/quality.local.json` | 忽略 | 本机 `programs`（命令名→本机程序路径），以及只在本机运行的 `steps` |
| `management/quality.state.json` | 忽略 | 批准指纹，由 approve 写入，不要手改 |

```json
{"schemaVersion":1,"steps":[
  {"name":"lint","level":"quick","cwd":"30-work/game","argv":["npm","run","lint"],"timeout":120}
]}
```

`quality.local.json` 示例：`{"schemaVersion":1,"programs":{"godot":"/Applications/Godot.app/Contents/MacOS/Godot"}}`。步骤的 `argv[0]` 写 `godot` 时就使用这个路径。

- 字段：`name`（唯一，最长 80 个字符）、`level`（quick / verify / release）、`cwd`（项目内相对目录）、`argv`（命令数组，不经过 shell）、`timeout`（1–3600 秒，默认 120）。
- 共享文件、本机文件里的步骤或 programs 有任何改动，都需要重新批准。在别处克隆来的项目也要重新批准。
- 请求某个等级时，它和所有前置等级都必须有步骤，否则一步都不执行。小项目没有 release 就跑 verify。

## 规则

- quick：任务收尾时的轻量只读检查。verify：重要功能完成时，加类型/编译检查和相关测试。release：发布前的完整回归和构建，不做真实发布，仍需人工体验验收。
- 优先复用工程已有的命令。不配置安装、部署、付款、删除或整库格式化命令；不新增依赖，不改全局环境，不放密钥。
- 失败时只返回输出的开头 1KB 和结尾 3KB，去掉颜色码，名称像密钥的环境变量值会显示为 `***`。超时会结束整组子进程。
- AI 不得自己批准，也不得改配置来让检查通过。最多自动修复两轮；失败、未运行或环境缺失时如实报告。不写 project.json。

各引擎的命令参考见启动包仓库里的 `docs/质量检查-引擎预设.md`。
