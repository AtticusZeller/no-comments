---
name: clean-comments
description: 清理存量代码注释和 docstring：逐条核实，然后删除、改写成代码、保留为 KEEP:，或修掉注释所辩护的临时方案。在接入 no-comments 之后清理旧代码，或用户要求清理注释时使用。
---

# clean-comments

no-comments hook 拦住新增的注释，这个 skill 清理已有的注释和 docstring。判断标准、[支持范围](https://github.com/AtticusZeller/no-comments#支持范围)和[已知局限](https://github.com/AtticusZeller/no-comments#已知局限)见 no-comments README。

下文的 `references/`、`scripts/` 都相对本 skill 所在目录。

执行下文的 `no-comments` 命令时，用 `uvx --from git+https://github.com/AtticusZeller/no-comments@v0.9.0 no-comments` 替换命令名，无须单独安装 CLI。

## 0. 前置检查

- `git status --porcelain` 必须为空。不干净就停下，告诉用户。
- 确认 `uvx`、`git` 和 `pre-commit` 可用。通过上面的固定版本运行 `no-comments --help`，确认有 `check`、`audit`、`strip` 和 `verify-strip`。启动失败或缺少子命令时停下并报告原因。
- 从当前提交新开一个分支，比如 `git switch -c clean-comments/<范围>`。记下起点提交，第 7 步要用。
- 业务仓库的 `.pre-commit-config.yaml` 里没有 no-comments hook 时，先加上，单独提交，比如 `chore: add no-comments pre-commit hook`。写法见 no-comments README 的「快速开始」，`rev` 用上面 uvx 命令里的版本号；仓库没有 `.pre-commit-config.yaml` 就新建一个只含这个 hook 的。这样清理之后新注释提交不进来，第 7 步也用它检查整个清理分支。
- 仓库用 typer、click、argparse 等框架提供命令行时，导出全部命令和子命令的 `--help` 输出，存到仓库外的临时目录，第 4、5 步之后各对比一次。

## 1. 列清单
本 skill 处理 Python、Shell、TypeScript（含手写的 `.d.ts`）、TSX、JavaScript（`.js`、`.jsx`、`.mjs`、`.cjs`）和 JSONC（含 `tsconfig*.json`、`jsconfig*.json`、`.vscode/*.json` 及 `*.jsonc`）。普通 `.json` 不在范围内。审查前按 README 的支持范围、仓库的生成配置和 hook 排除规则筛出源码文件，显式传给 `audit`；它不会读取 hook 的 `exclude`。跳过生成文件和第三方源码。

运行 `no-comments audit <范围>`，把原始输出保存到仓库外的临时文件 `audit.txt`。业务仓库 `.pre-commit-config.yaml` 里 no-comments hook 配了 `--allow` 的，带上同一组参数。

用户没有指定范围时，用起点相对 main 改动过的文件：`git diff --name-only main...<起点>`，不算第 0 步加 hook 的提交。结果为空就问用户要范围；无人值守时停下，在报告里说明。

按目录分批，每批大约 50 条。

## 2. 审查

每一批新开一个只读子 agent，prompt 依次拼接：`references/reviewer.md` 全文、`references/investigate.md` 全文、仓库根目录和本 skill 目录的绝对路径（子 agent 要用其中的 `scripts/evidence.sh`）、这一批的 audit 输出。审查 JavaScript、TypeScript、TSX 或 JSONC 时，在 prompt 末尾补充本节的语言规则，并说明 KEEP 建议以 `// KEEP: ...` 或 `/* KEEP: ... */` 覆盖审查提示中的 `# KEEP: ...` 示例，不写 JSX 花括号。

- Claude Code 用 Agent 工具，类型 `general-purpose`。Codex 用 `spawn_agent`。
- 没有子 agent 能力的环境（比如没装扩展的 Pi）：自己按这份 prompt 重新审一遍，审查时只读不改。
- 写注释的 agent 倾向于为自己的注释辩护，所以判定必须由一个新的视角做出，不要沿用写代码时的判断。

JavaScript、TypeScript 和 TSX 的约束优先用类型、命名常量、可辨识联合类型、测试或 lint 规则表达，不把普通 JSDoc 换个前缀保留下来。编译器读取的指令（`@ts-expect-error`、`@ts-ignore`、`@ts-nocheck`、`@ts-check`、`@jsx`、`@jsxFrag`、`@jsxImportSource`、`@jsxRuntime` 及文件头三斜线指令）及 JavaScript 中带 `@type`、`@param`、`@typedef` 等类型或声明标签的 JSDoc 不按普通注释删除或改写。这类 JSDoc 块及其与相邻代码之间的内容须保持原样；另行调整类型时，同时验证声明产物。其余需改动的编译指令按 WORKAROUND 或 ENCODE 单独处理：先调整类型、代码或编译器配置，再手动移除指令，并用项目类型检查验证；JSX 指令还要验证编译产物。`eslint-disable` 先验证 lint，确认不再需要才能 DELETE。默认放行项不在 audit 清单内，具体见 README 的「放行」一节。

JSONC 中复述字段或划分小节的注释按普通注释审查。可以用配置的 schema 或实际加载配置的测试表达约束。第一批改动不能改键或值。

## 3. 核对审查结果

主 agent 先核对每批审查结果的 `路径:行号:列号` 集合与该批 audit 输出完全一致，每个位置恰好出现一次。漏项、多项或重复项交回子 agent 修正，再核对。位置对齐后逐条核对：

- KEEP 和 ENCODE 必须附上 `references/investigate.md` 规定的证据。没有证据或证据含糊的，改判为 DELETE。
- WORKAROUND 必须写明 hack 在哪几行、它在掩盖什么症状、推断的根因是什么。缺了这些就驳回。
- 越过范围、或要求改业务逻辑的意见，直接驳回。
- 被驳回的条目带上驳回原因，交给子 agent 重审一次。第二次仍被驳回的，记为「待解决」，不再重跑。

## 4. 第一次提交：只动注释

把核对好的审查行合并成仓库外的 UTF-8 纯文本 `review.txt`，每行写 `路径:行号:列号 | 判定 | 理由 | 证据 | 建议写法`，不带表头、代码围栏或「范围外」记录。「待解决」的条目不写入。回到运行 audit 的目录，一次应用整张表：

```sh
no-comments strip /临时目录/review.txt --audit /临时目录/audit.txt
```

命令重新提取注释，核对每条的位置、类型和开头 60 个字符；有任何不一致就整体停下，不写文件。它只应用 DELETE 和 KEEP，从原位置靠后的条目改起。DELETE 清除整行注释或行尾的对应注释段；Python docstring 按语法树删除，函数或类体没有其他语句时补 `...`。Python 和 Shell 的 KEEP 用建议里的 `# KEEP: ...`，建议只能构成一段注释，按语句起始行的缩进放在代码上方；docstring 改为 `"""KEEP: ..."""`。JavaScript、TypeScript、TSX 和 JSONC 的 KEEP 建议用 `// KEEP: ...` 或 `/* KEEP: ... */`，工具保留原注释类型和位置。删除纯 JSX 注释时，工具移除空花括号和因此形成的空行；若会改变 JSX 文本子节点或语句结构，则拒绝写入，单独调查该条目。WORKAROUND 和 ENCODE 留给后续提交。

仓库配了 formatter 时，只对改动过且起点已格式化干净的文件跑；先用检查模式（比如 `ruff format --check`）在起点核实。然后做三项检查：

1. `no-comments verify-strip --base HEAD` 必须以 0 退出。若改动了 JavaScript、TypeScript 或 TSX，另跑项目自己的类型检查（如有）；JSONC 校验会比较解析后的值；若改动了 Shell 的 CRLF 行尾注释，验证受影响脚本的执行结果。逐个检查被删的 docstring 是否被框架读取；需要保留的帮助文本在第二次提交里改用 `help=`、`description=`。第 0 步导出过 `--help` 的，重新导出并对比，只允许缺少已删 docstring 提供的帮助文本。
2. 对改动过的文件用相同的 `--allow` 重跑 audit。DELETE 和 KEEP 不应再出现；剩下的必须能对回 WORKAROUND 或 ENCODE 条目，核对时使用改写后的行列号。如果「待解决」项仍出现在复查结果中，列为阻塞项，报告后不提交。
3. `git diff` 中每处改动都必须能对回审查表中的条目，包括 KEEP 的挪动和补上的 `...`。对不上的列进报告，不提交。

跑全部测试，通过后提交，比如 `chore: remove stale comments`。

## 5. 第二次提交：改写成代码

- ENCODE 项按 `references/encodings.md` 处理，选成本最低的写法，然后删掉原注释。
- 用户在场时，先列出每一项的方案，用户批准后再改。无人值守时，只有调用方事先授权了才改；否则只删注释，把约束记为「未落地」。
- 第 0 步导出过 `--help` 的，重新导出，必须和第 0 步的输出完全一致。
- formatter 的要求同第 4 步。跑全部测试，通过后提交。

## 6. 第三次提交：重新设计

WORKAROUND 项按 `references/redesign.md` 处理：

- 先写一个测试，把现有行为，或者 hack 所防止的那个问题，固定下来。测试名本身要说明它锁住了什么。
- 满足「范围内修复」条件的：修根因，去掉 hack 和它的注释，跑全部测试，通过后提交。
- 不满足的：不改代码，按模板写出草图，交给用户；`gh` 可用并且仓库在 GitHub 上时开 issue。普通注释可以删；仍然生效的编译指令保留并记入待解决事项。
- 用户在场时，范围内修复也要先给方案，批准后再动手。无人值守时只写测试和草图，不改代码。

## 7. 验证

- 全部测试通过。
- `pre-commit run no-comments --from-ref <起点> --to-ref HEAD` 通过，整个清理分支没有新增注释。
- 用同一组 `--allow` 重跑 `no-comments audit <范围>`。命令须正常退出，若仍有违规，逐条核对并列入待解决事项。`KEEP:` 不出现在 audit 中，用 `rg -n 'KEEP:' <范围>` 核对保留项和报告里的清单是否一致。

## 8. 报告

- 每类判定各有多少条；
- KEEP 清单，附证据；
- 已改写成代码的项；
- 已完成的重新设计；
- 待解决的事项：草图或 issue 链接、未落地的约束、第二次仍被驳回的条目。
