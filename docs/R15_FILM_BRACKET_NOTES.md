# 胶片模拟包围支持自定义胶片 — 排查记录（r15）

**结论**：X-E4 v2.01 SD 启动补丁中，胶片模拟包围的三个位置（`0x0438/0x0439/0x043a`，菜单 `FILM SELECT 1/2/3`）原先只认原厂胶片（键 0..24），新增的 `NN / RA / L1–L10`（键 25..36）在菜单、可用性、值翻译、拍摄映射四处都被拦下。本次逐层修复，离线 Unicorn 与原厂回归全部通过（提交 `97592ab`）。

## 1. 根因链（四个环节 + 一个地址误判）

| 层 | 原厂行为 | 修复 |
|---|---|---|
| 菜单数据 | 3 个包围菜单 descriptor 从未被重定位；`menu_meta` 只有 7 条，SD 加载器只填 7 个菜单 | 重定位 3 个 descriptor 并各扩展 12 项（键 25..36，行 48 B：`w0=0, w1=自定义 150×42 胶片图标 GVFF, w2=名称 rid`）；`menu_meta` 7→10，加载器 `mov r5,#10` |
| 可用性 | `0x1142e64` 对 0x438 族 25..36 返回 0 → `0x116b6b8` 提前返回，不刷新 UI 缓存 `0x1a70598+k`，0x814 镜像恒为原厂值 | 钩子 `0x010255a8`：0x438/439/43a 且 25..36 → 1，其余回原函数 |
| 值翻译 | 共享表 `0x014b8110` 只有 23 行（+FFFF），无 25..36；反查 `0x1183f2c` / 写 UI 镜像 `0x1f3adb4` 得 0 | SLOT_A 新表 = 原厂 23 行原样 + 12 行 `(25+i, 0x7ffffffe, 25+i, 0x7ffffffe)` + FFFF；指针 `0x1687464/68/6c` 改指新表；新行两列互为恒等，正查/反查均往返 |
| 拍摄生效 | ctx 构建 → `0x2000300` → `0x1fffdcc`（胶片值→ISP 类别/ID_OFF）对 25..36 输出 0，无 LUT | 钩子 `0x01fffdcc`（stub `0x1d85ad0`，52 B）：25/26 → class 10 + ID_OFF 1/2（NN/RA donor），27..36 → class 6 + ID_OFF 3..12（SD LUT 槽）；其余走原厂 `push {fp}; b 0x1fffdd4` |

**地址误判**：3 个包围 descriptor 的真实起点是 `0x0150880c / 0x01508c54 / 0x0150909c`（早先按 `+4` 读到的是错位视图，导致 `words[1]` 被当成 `0x8`）。改正后它们的 `words[5]=keys`、`words[6]=rows` 与其他菜单字段布局一致，通用重定位代码与 `+20/+24` 补丁偏移直接适用，无需特例。

## 2. 验证中新发现的测试框架问题（非固件问题）

`verify_fullisp` 新增 12 槽位路由断言后偶发 `UC_ERR_FETCH_UNMAPPED`、PC=0。单步跟踪显示执行到 `ctx_film` 末尾 `bx lr` 返回 0——根因是 Unicorn 的 `emu_start` 仅当 `until` 地址没有已缓存的翻译块时才可靠中断；`0x1ff2058` 对应的 TB 在建好后被直连跳转命中，跳过了 until 检查，导致函数没停在断言点而是继续跑飞。**修复**：`Replay.run()` 对 `stop != RET` 的调用先 `ctl_remove_cache(stop, stop+4)`，之后 12 槽位测试稳定通过。

## 3. IMG6 代码空洞“剩 0 字节”边界核查

- `ctx_film`（52 B）放入 IMG6 尾部 `0x1d85ad0` 后，两个 IMG6 空洞**恰好填满**：
  - `IMG6_a` `0x01d85600–0x01d85fff`（2,560 B，36 桩）→ 最后 `get_430_inact`（`0x1d85ff4`，12 B）止于 `0x1d85fff`；边界 `0x1d86000` 起是原厂代码（`cmp r1,#0`），未被覆盖。
  - `IMG6_b` `0x02412dc0–0x02412fff`（576 B，11 桩）→ 最后 `exif_film_veneer`（`0x2412ff4`，12 B）止于 `0x2412fff`；边界 `0x2413000` 起是原厂数据表，未被覆盖。
- **无运行期风险**：空洞只在构建期写入；`alloc_stub` 写前断言目标区全零（复用死代码区则断言与原字节一致）且 `len % 4 == 0`，多占 1 B 会当场报错，不会静默覆盖后续代码；放不下时抛 `ValueError((name, len, gaps))`，构建失败、不产出固件。
- **容量现状**：全固件剩余可写代码空洞仅 48 B（IMG5 零区 16 B + 死代码区 4 B + 28 B）。后续加桩需先压缩/合并现有桩或把逻辑放进 SLOT_A；IMG5 死区位于 `0x0127xxxx`，距 IMG7（`0x03a5xxxx`）约 42 MB，超出 ARM 直接分支 ±32 MB 范围，需经 IMG6 或寄存器间接跳转。

## 4. 验证与产物

- `python -B build.py --validate`：**19/19** Unicorn 测试 + 全部 `verify_fullisp` 断言（含 0x438 族往返、可用性、`0x1fffdcc`、12 槽位 → LUT 2..13 路由）。
- `build.py --check`、`deploy_sd.py --check` 通过；`output/XE4_HYB2_XPAN_FULLISP_XM5_v201_r14/` 已重建并恢复 10 个 LUT 与 `luts_report.json`：
  - `ffinit.bin` 43,584 B `sha256 46b57783892be4d1292929b339bb479595e6fe434bf35958e11b763c8567e9c6`（crc32 `0x357057b0`）
  - `ffboot.bin` 495,544 B `sha256 636756d73afb8d463ee40082e056baed02b71565407d391796d5ca49f4eb0e83`（crc32 `0x88c2740d`）
- 文档已同步：`README.md`、`README_ZH.md`、`docs/HARDWARE_VERIFICATION.md`。

## 5. 待实机确认

1. 拍摄菜单 → 胶片模拟包围 → `FILM SELECT 1/2/3`，三个下拉均应出现 `NOSTALGIC Neg.`、`REALA ACE`、`L1`–`L10`，无空洞/错序。
2. 三个位置分别选 `NN`、`L1`、`L10` 拍一组包围，三张应各自套用对应胶片/三层 ISP。
3. 切回原厂档位（如 Velvia）拍包围，行为应与原厂一致。

## 6. 后续修复（r16）：包围照片的 EXIF FilmMode 与回放徽标

**现象**：胶片模拟包围可以选自定义胶片，但包围成片回放不显示自定义 LUT 徽标（单张拍摄正常）。

**根因**：回放徽标链路的源头是 EXIF `FilmMode (0x1401)` getter `0x02167ebc`。原厂只按 `ctx[0x5c4]` 查 20 项跳表（键 1..20）；单张拍自定义胶片时 `ctx[0x5c4]` 落在 `0x2167ff8` 这一路（由 1c 的 SLOT_A 桩按 CTRL 槽位给出 `0xA00/0xB00/0x901..`）。而胶片模拟包围各张在 `0x02170120` 处把每帧原始胶片键 `ctx[0x614]` 拷到 `ctx[0x5c4]`（`ctx[0x5ac]==6`），自定义键为 `25..36`，超出跳表范围，直达 `0x02168040` 返回 0 → EXIF `FilmMode=0` → 回放解码拿不到 `0xA00/0xB00/0x901..` → 无徽标。

**修复（含一次基准修正）**：在 getter 入口 `0x02167ebc`（`push {r4, r5, fp, lr}`）加钩，直接跳 SLOT_A 桩 `exif_film_bracket_hook`（IMG6→SLOT_A 距离约 19.8 MB，直接 `b` 可达，无需 IMG6 跳板）：
- 初版按「包围 `ctx[0x5c4]` = 菜单原始键 25..36」映射，实机发现 L1/L2/L5 回放显示成 L3/L4/L7（整体 +2）。原因：包围流水线写入 `ctx[0x5c4]` 的是 **自定义胶片索引 `27..38` = `25 + 路由选择值`**（选择值 2..13 = NN/RA/L1..L10，即 `26 + ID_OFF`，与 SD 加载器 `ml_finalize` 的 `first_key+2` / `base_count+2` 偏移一致），不是原始键 25..36。
- 修正后：`ctx[0x5c4] - 27 <= 11` → `27→0xA00`、`28→0xB00`、`29..38→0x901..0x90A`，`bx lr` 返回（不压栈）；
- 其余值（含 25/26）：原样执行 `push/add fp/ldrb r3,[r0,#0x5b0]` 后跳回 `0x02167ec8`，原厂逻辑不变。

`0x02167ff8` 的原钩子保留（单张路径不受影响）。离线验证：`verify_fullisp` 对 5 种 mode × 值 0..39 做原厂一致性/自定义码断言（stock 125 + bracket 60 + slot 16），`build.py --validate` 全过。
