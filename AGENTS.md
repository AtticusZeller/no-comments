# AGENTS.md

本仓库是 `no-comments`：既提供拦截新增注释和 docstring 的 Git hook，也提供存量审查、改写和校验命令。语言范围、命令用法和已知局限以 [README](README.md) 为准。`CLAUDE.md` 是指向本文件的符号链接。

## 设计

### 模块职责

| 模块 | 职责 |
| --- | --- |
| `cli.py` | 解析参数，串起 `check`、`audit`、`strip`、`verify-strip` 的流程，决定退出码 |
| `detect.py` | 为命令和回放统一按路径或 shebang 判断语言，包括按名称或目录识别 JSONC |
| `strip.py` | `verify-strip`：判断工作区相对 base 是否只改了注释和 docstring |
| `rewrite.py` | `strip`：先用原始 audit 核对审查表，再按原坐标逆序应用 DELETE 和 KEEP |
| `diff.py` | 调用 git：列出改动文件，解析新增行号和旧路径，确定旧版本 ref，批量读取旧版本内容 |
| `compare.py` | 按文本出现次数比较整个改动的新旧版本，选出新增的注释 |
| `allow.py` | 默认放行规则和 `--allow` |
| `report.py` | 规则编号 `CODES`、输出格式、结尾提示；违规里有张量形状注释时追加一条 jaxtyping 提示，每次运行只打印一次 |
| `langs/__init__.py` | `Comment`、`Kind`、`ParseError`，以及把一行里接连的几段注释拆开的 `comment_segments` |
| `langs/python.py` | 用 `tokenize` 提取注释，用 `ast` 提取单独成句的字符串 |
| `langs/shell.py` | 用 tree-sitter-bash 提取 `comment` 节点 |
| `langs/typescript.py` | 用同一套 Tree-sitter 实现为 TypeScript、TSX 和 JavaScript 提取注释、识别指令和比较代码 |
| `langs/jsonc.py` | 定位注释和尾逗号，用空白保留偏移后交给标准库解析 JSON 值 |

### 数据流

`check` 依次经过五步：

1. `collect_changes` 先用 `--name-status` 列出改动文件，再只对支持语言的文件做内容 diff，得到新增行号和旧路径。
2. `base_revisions` 确定旧版本。
3. 这次改动涉及的所有支持语言的文件，新版本从暂存区或 `TO` 批量读取，旧版本从基准提交批量读取，都用同一个 `extract()` 提取注释。
4. `new_comments` 按出现次数选出新增项，只保留传入文件里的，再交给 `is_allowed` 过滤。
5. `report` 输出结果。

`audit` 跳过第 1、2、4 步的 diff 和比较，直接提取、过滤、输出。

### 关键决策

- diff 分两步：`git diff --name-status -z -M` 列出改动文件和改名关系，再只对新旧路径中有支持语言的条目执行 `git diff -M -U0 -- <路径>`。改名的两端都在路径列表里，所以改名识别不受影响；无关的二进制文件、lock 文件、第三方代码不再参与内容 diff，耗时和内存不随它们增长。路径列表过长时退回不限路径。
- diff 命令固定带上 `--src-prefix=a/`、`--dst-prefix=b/`、`--no-relative`、`--no-ext-diff`、`--no-textconv`、`-c core.quotepath=off`，避免受用户 git 配置影响。解析路径时要处理 C 风格引号，以及含空格的路径末尾的 TAB。`---` 和 `+++` 只在第一个 `@@` 之前当作文件头解析，因为 `-U0` 的内容行也可能以它们开头。
- 旧版本的 ref 这样取：
  - 暂存区模式用 `HEAD`；还没有任何提交时，旧版本为空。
  - 范围模式用 `git merge-base FROM TO`，和 `FROM...TO` 的 diff 基准一致。
  - 暂存区模式下如果正在 merge，取 `HEAD` 和 `MERGE_HEAD` 两边的并集，同一文本的次数取较大值，这样对方分支带来的注释不算新增。
- 比较的依据是出现次数，范围是整个改动：把这次 diff 涉及的所有文件的旧版本合起来计数，新版本同样合起来计数。同一文本多出 k 次，就在新增行上按路径和位置顺序报告至多 k 条；同一文件（含改名）的 diff 替换块中按规范化文本逐一配对旧注释和新注释，不依赖块内行号相同；TypeScript 同文本注释有新增时，只有每条旧注释都能用所在声明的标识符唯一配对，才按声明名配对；否则仍按块内出现顺序配对。配对的注释视为保留。合起来算是为了让拆分、合并文件和 git 没识别出的改名不产生误报；用次数而不用集合，是为了新加一条和已有注释文本相同的注释时也能报出来。pre-commit 可能把文件分给多个进程，每个进程都按整个改动计算、只输出自己拿到的文件，所以结果和分组无关。
- 比较前先规范化文本。注释取去掉开头所有 `#` 和空白后的内容，这样取消注释一段代码时其中原有的注释不算新增；docstring 用 `inspect.cleandoc` 规范缩进，挪进类里重新缩进不算新增。
- Python 和 Shell 用 `comment_segments` 切分注释 token，再逐段放行和比较。去掉 `#` 和空白后为空的段并入下一段，避免把 `#   # 注释` 拆出空注释。
- `ast.parse` 时屏蔽 `SyntaxWarning`，用户代码里的非法转义不会在 hook 输出里留下无文件名的警告。
- 按语法识别注释，不用正则：Python 注释用 `tokenize`，单独成句的字符串用 `ast`，Shell、TypeScript、TSX 和 JavaScript 用 Tree-sitter。JSONC 先识别字符串、注释和分隔符，再解析 JSON。字符串、heredoc、模板和 JSX 文本里的注释符号不参与提取。TypeScript 注释用原始字节位置计算语言行号与 Git 行范围；前者用于输出，后者用于匹配新增行。多行块注释按整个范围匹配，输出保持每条违规一行。
- TypeScript 兼容解析在任何嵌套层级查找 Tree-sitter 定位的模块修饰符和属性。先用 import 语法核验属性，再在用于解析的副本中掩去兼容内容，保留注释及其字节坐标；文件必须重新解析成功，且属性须属于模块声明；重导出源和 `with` 之间不能有换行。Tree-sitter 若把跨行的 `++` 或 `--` 错挂成后缀运算符，兼容解析把操作数和运算符之间的空白及注释投影为实际换行，再重新解析；提取仍使用被投影注释的原始字节范围。`check` 比较时将解析失败的旧版本视为空。

### 清理校验

`verify-strip` 读取 base 版本（`git cat-file`）和工作区版本。`strip` 和 `verify-strip` 复用 hook 的解析方式比较代码，不另写一套：

- Python：`ast.parse` 后去掉所有单独成句的字符串，以及 `pass` 和单独的 `...`，再比较 `ast.dump`。`ast` 本身不含注释；去掉 `pass` 和 `...` 是因为删掉唯一的 docstring 后要补一个占位语句。删掉的 docstring 按「所属的类或函数名」比对两边，列成提示。
- Shell：用 `langs/shell.py` 定位注释，按 LF 分行比较，保留代码中的 CR 和注释末尾的 CR 数量。`strip` 拒绝改写 CRLF 行上的注释。校验不从代码中排除反引号或可能接在续行前一个词上的候选；遇到疑似误识别的 heredoc 结束标记或扩展通配符时拒绝比较。这些保护不影响 `check` 和 `audit` 的提取。真实 Bash 回归验证改写不改变输出。
- `strip` 和 `verify-strip` 在原始字节上比较生效的 shebang；Python 文件还用 `tokenize.detect_encoding` 检查生效的编码声明。
- TypeScript、TSX 和 JavaScript：复用注释范围与兼容语法树，比较去掉注释后的节点结构和 token，保留模块修饰符、属性、字面量和 JSX 文本子节点。比较时把跨行块注释中的换行按真实换行解析；只有合法的可选尾逗号才从签名省略，类型实参、剩余参数或绑定模式的尾逗号保留；动态导入的尾逗号也保留，因为合法性取决于编译模块选项。编译指令按 TypeScript 的空白规则识别并单独比较：同一物理行最后一条抑制指令生效，记录它实际覆盖的 token 范围；`@jsxRuntime` 只记录实际生效的 `classic` 或 `automatic`。`strip` 改写后用同一比较验证。JavaScript 的 `/** ... */` 块内只要出现 `@` 或反斜杠，就按编译指令保护整块及相邻代码 token 之间的原始字节，无需推断 TypeScript 的附着规则。脚本的 `html_comment` 节点与 `comment` 共用提取和排除规则；模块在解析入口拒绝 `html_comment`。`.js` 先按最近的 `package.json` 判断模块类型；Git 检查和回放从被检查的版本读取包配置；`verify-strip` 直接拦截 Git diff 中 `package.json` 的任何改动，不解析清单或推算受影响文件。
- JSONC：`strip` 和 `verify-strip` 比较同一解析器返回的值。数字保留精确的十进制值，并与布尔值区分；空白或只含注释的 `tsconfig*.json` 和 `jsconfig*.json` 按空对象处理。新增或删除 JSONC 文件仍算值改动。
- 其他语言的文件一侧不存在时按空文件处理，所以新增或删除含代码的文件算代码改动。改名用 `--no-renames` 拆成删除和新增。

### clean-comments skill

`skills/clean-comments/` 按 [skills](https://github.com/vercel-labs/skills) 的目录约定组织，`npx skills add . --list` 能列出：

- `SKILL.md`：触发描述和八步流程。CLI 通过 `uvx --from git+https://github.com/AtticusZeller/no-comments@vX.Y.Z no-comments` 调用，版本写死为本仓库当前版本，用户不用单独安装，skill 和 CLI 也不会版本错配。
- `references/reviewer.md`、`references/investigate.md`：审查子 agent 的 prompt，原样拼接后交给子 agent。
- `references/encodings.md`：约束到代码的对照表。`references/redesign.md`：WORKAROUND 的处理和草图模板。
- `scripts/evidence.sh`：收集一段代码的 blame、`git log -L` 和 PR 描述，只依赖 git，`gh` 可选。

`tests/fixtures/cleanup/` 是效果样例：一个小项目，四类判定都有，预期结果写在 `expected.md`。`tests/test_skill.py` 检查 `expected.md` 覆盖了样例里的每一条注释、样例的测试能通过、去掉 BOM 那条 workaround 会让测试失败；判定本身要人工跑 skill 对比。这个目录故意带注释，pytest 收集、本仓库的 hook 和自检测试都排除了它。

## 开发

```sh
uv sync
uv run pytest
pre-commit install
```

本仓库自己的 hook 写在 `.pre-commit-config.yaml` 里，用 `repo: local` 通过 `uv run` 调用。

集成测试会调用 `pre-commit try-repo` 并执行真实的 `git commit`，需要 PATH 上有 `pre-commit`：本地缺少时这些测试跳过；在 CI 里（`CI=true`）缺少时，`test_ci_runs_integration_tests` 会失败。`try-repo` 只带上已跟踪或已暂存的文件，新建的模块要先 `git add` 再跑测试。

## 修改约束

每条约束后面注明由什么来保证：

- 本仓库不写注释和 docstring。由 `test_repository_source_has_no_comments` 和 pre-commit hook 强制。
- 运行依赖只有 `tree-sitter`、`tree-sitter-bash` 和 `tree-sitter-typescript`。由 `tests/test_docs.py` 强制。
- 改放行规则时，同时改 `allow.py`、README 的放行表和对应测试。由 `tests/test_docs.py` 强制两边一致。
- 改规则编号时，同时改 `report.CODES` 和 README。由 `tests/test_docs.py` 强制。
- 新增语言时，先复用 `langs/` 中适用的解析逻辑，再更新 `detect.path_language`、README 支持范围和 `check`、`audit`、`strip`、`verify-strip` 的行为测试。pre-commit 把常规文本文件交给 CLI，JSONC 不依赖 `identify` 的扩展名标签；由 `test_try_repo_blocks_violation_then_passes` 覆盖。
- 改 README「规则」一节时，同步检查 `skills/clean-comments/references/reviewer.md` 和 `encodings.md` 是否要跟着改。改了 `references/` 下的文件，按 `tests/fixtures/cleanup/expected.md` 人工跑一遍样例。靠评审保证。
- skill 用到了 CLI 的新功能时，必须在同一个 PR 里升版本号，合并后马上打 tag：`main` 上的 skill 会立即被 `npx skills add` 拉到，它写死的版本必须已经存在。靠评审保证。
- 不实现 issue 以外的功能；遇到需要决定的分歧，开 issue 记录，不自行扩展范围。靠评审保证。

## 文档维护

文档和代码在同一个 PR 里更新：用户能看到的行为变了，就更新 README；设计变了，就更新本文件的「设计」一节。README 只写当前行为，没解决的问题放进 GitHub issues。

## 真实仓库回放

`scripts/replay.py` 在真实仓库的提交历史上逐个提交以范围模式运行 `check`，并用独立的方法核对结果：按 `--no-renames` 列出改动文件，自己计算每段文本新增的次数和落在新增行上的条数，与工具报出的条数逐个比较。不一致记为 `mismatch`，同时统计退出码 2、警告和超过 2 秒的提交。脚本在临时 worktree 里检出提交，不影响被测仓库的工作区。

```sh
uv run python scripts/replay.py --commits 200 --out /tmp/replay <本地仓库路径>...
```

`--tool` 可以指定别的版本的可执行文件，用来和旧版本对比。回放需要网络和较长时间，不进 pytest 和常规 CI。

## 发布

按以下步骤发布：

1. 在这些公开仓库的完整克隆上回放，`mismatch`、`exit2`、`warning`、`slow` 都为 0，或者每一项都有对应 issue：AtticusZeller/sing-box-cli、psf/requests、pallets/click、fastapi/typer、nvm-sh/nvm、acmesh-official/acme.sh。维护者自己的私有仓库在本地回放，结果不进仓库。
2. 改 `pyproject.toml` 里的 `version`，然后运行 `uv lock`。
3. 更新 README 的 pre-commit `rev`、Lefthook 和 Husky 的 `uvx` 命令、独立 CLI 示例，以及 `skills/clean-comments/SKILL.md` 的 `uvx` 命令。`tests/test_docs.py` 和 `tests/test_skill.py` 检查这些固定版本与 `version` 一致。
4. 合并到 `main` 后，打标签并推送：`git tag -a vX.Y.Z -m vX.Y.Z && git push origin vX.Y.Z`。
