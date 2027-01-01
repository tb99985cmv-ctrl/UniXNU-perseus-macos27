# v32 已验证启动镜像（纯内存引导，不动 userdata）

构建：完全未改动的官方 `scripts/pack-perseus-darwinboot.py`（UniXNU `0f4949e0e7edfdda2d2484a9bd519c00f40348d9`、DarwinBoot `e27fa7b0708023282b7bc9850e2b913efe96b51c`），在 CI `ubuntu-22.04` 上使用 liblzma `5.2.12` `_lzma` 模块完成官方 `boot_template.replace_loader` 往返验证。

产物分支：`v32-boot-image`（已独立二次核验）

- 不可变下载地址（commit-pinned）：
  `https://raw.githubusercontent.com/tb99985cmv-ctrl/UniXNU-perseus-macos27/9620bfb693fabb33e1adeba3142a6e15eb48f1c8/boot_perseus_v32_darwinboot.img`
- 文件大小：`56,442,880` 字节（53.83 MiB，小于 192 MiB = `201,326,592` 上限）
- SHA-256：`09259f21ecbeda61845414a78e036c8d1ceee7834a378835971fedf354ea27c8`
- `manifest.json`（同分支）：`darwinboot_revision = e27fa7b0708023282b7bc9850e2b913efe96b51c`，`data_volume_uuid = 4D30405A-82A9-467C-8814-33244E3E1ADD`（与内核绑定一致）

## Windows 端操作（PowerShell）

```powershell
$dir = "C:\Users\L\Doubao\v32-verified"
New-Item -ItemType Directory -Force $dir | Out-Null
curl.exe -L --retry 4 -o "$dir\boot_perseus_v32_darwinboot.img" "https://raw.githubusercontent.com/tb99985cmv-ctrl/UniXNU-perseus-macos27/9620bfb693fabb33e1adeba3142a6e15eb48f1c8/boot_perseus_v32_darwinboot.img"
(Get-FileHash "$dir\boot_perseus_v32_darwinboot.img" -Algorithm SHA256).Hash.ToLower()
# 必须输出 09259f21ecbeda61845414a78e036c8d1ceee7834a378835971fedf354ea27c8

$fb = "C:\Users\L\Desktop\123\bin\tool\Win\fastboot.exe"
& $fb devices
# 确认手机处于 fastboot 后，纯内存引导（绝不 flash boot，不写 userdata）：
& $fb boot "$dir\boot_perseus_v32_darwinboot.img"
```

串口要求：115200 8N1 **纯被动监听**，绝不发送 `K` 或回车（任何串口输入都会打断 `timeout = 0` 自动启动）。
优先复用电脑上已有的 `C:\Users\L\Doubao\run_v32_flash.ps1`（先读其参数）；**禁用 `run_ram_test_v9.ps1`**（4 秒发 `K\r`）。

当前 defconfig 为无头调试配置（`NATIVE_MOBILE_DISPLAY=n`、`LEGACY_DISPLAY=n`、`ADRENO=n`），首轮判据为串口出现 NativeRamBlock 就绪、NativeUfs start、根卷挂载（不再卡 `Waiting on ... IOMedia`）、Data 卷与 launchd。

## 下一阶段（依据串口日志分支推进，不盲刷）

1. 若串口卡 `AppleImage4` 等 `IOAESAccelerator`（已实测 v32 `kernel.macho` 内 `SoftwareAES` 为 0，官方 `sheng` 在 `26C5035r` 要求编入 `SoftwareAES`）：
   - 官方组件：`SoftwareAES`（`https://github.com/UniXNU/SoftwareAES.git`，pin `f0a748968973a1eb865d431e358cf1be902dbb11`），`os_abi` 已包含 `macos-27.3-26C5035r`；
   - 官方构建项：`build-arm-driver.py SoftwareAES` → `build-software-aes-bindings.py`；
   - 加入 `components.include` 与 `kernel.archives`（放在 corecrypto 之后、UFS 之前），重新走内核 PAC + SDM845 补丁与 FIPS 重封链。
2. 根卷/Data/launchd 串口打通后再开显示：参考官方 `UniXNU-sheng` 的 `macos-27.3-26C5035r` override（`NATIVE_LEGACY_DISPLAY=y`、`gpu_backend=native`、NativeMetal GPU addon `gpu_addon=true` 与对应 `kernel_args`），并按需评估官方 PR #464（cacheable 切换前 flush）、PR #465（uncached DRAM 映射 Normal non-cacheable，修 CoreGraphics IOSurface SIGBUS）。
3. 关注 PR #485（官方 `devicetree.py` 原生给 interrupt-controller 同时输出 `AAPL,phandle`）：一旦合入 UniXNU `main`，更新官方 pin 并撤掉本地后补 phandle 别名的临时步骤。
