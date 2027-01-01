> [!IMPORTANT]
> **Independent Fork Disclaimer:** This repository (`cook0001/OpenCore-Legacy-Patcher`, published via [oclp.patchcraft.dev](https://oclp.patchcraft.dev/)) is an **independent, unofficial fork** of official upstream [dortania/OpenCore-Legacy-Patcher](https://github.com/dortania/OpenCore-Legacy-Patcher).
> This fork and its maintainer (Daniel Cook / `@cook0001`, PatchCraft) are independent and **not affiliated with, endorsed by, sponsored by, or supported by Dortania, Dhinak G, Mykola Grymalyuk, Albert Steinhof, BridgePatcher, or Apple Inc.**
>
> * Official upstream releases and documentation: [dortania/OpenCore-Legacy-Patcher](https://github.com/dortania/OpenCore-Legacy-Patcher)
> * **Non-T2 Intel Macs only:** Apple T2 Intel Macs are not supported in this repository. For dropped Intel T2 Macs on macOS Tahoe, use [cook0001/T2-OCLP-RnD](https://github.com/cook0001/T2-OCLP-RnD) ([t2oclp.patchcraft.dev](https://t2oclp.patchcraft.dev/)).
> * Bug reports, questions, and support requests for builds from this fork must be filed on [cook0001/OpenCore-Legacy-Patcher Issues](https://github.com/cook0001/OpenCore-Legacy-Patcher/issues). Do not ask Dortania or official upstream support channels for support with this fork.
> * Attribution ([BSD 4-Clause](./LICENSE.txt)): *This product includes software developed by Dortania and OpenCore Legacy Patcher contributors.* *This product includes software developed by Albert Steinhof and BridgePatcher contributors.*
> * **Open source & transparency:** All source code is public and contains no malware. Anyone is welcome to inspect, audit, or build any part of the code from source at any time (see [SOURCE.md](./SOURCE.md)).

<div align="center">
             <img src="docs/images/OC-Patcher.png" alt="OpenCore Patcher Logo" width="256" />
             <h1>OpenCore Legacy Patcher</h1>
</div>

A Python-based project revolving around [Acidanthera's OpenCorePkg](https://github.com/acidanthera/OpenCorePkg) and [Lilu](https://github.com/acidanthera/Lilu) for both running and unlocking features in macOS on supported and unsupported Macs.

Our project's main goal is to breathe new life into Macs no longer supported by Apple, allowing for the installation and usage of macOS Big Sur and newer on machines as old as 2007.

Noteworthy features of OpenCore Legacy Patcher:

* Support for macOS Big Sur, Monterey, Ventura, Sonoma, Sequoia, and Tahoe
* Native Over the Air (OTA) System Updates
* Supports Penryn and newer Macs
* Full support for WPA Wi-Fi and Personal Hotspot on BCM943224 and newer wireless chipsets
* System Integrity Protection, FileVault 2, .im4m Secure Boot and Vaulting
* Recovery OS, Safe Mode and Single-user Mode booting on non-native OSes
* Unlocks features such as Sidecar and AirPlay to Mac even on native Macs
* Enables enhanced SATA and NVMe power management on non-Apple storage devices
* Zero firmware patching required (ie. APFS ROM patching)
* Graphics acceleration for both Metal and non-Metal GPUs

----------

Note: Only clean-installs and upgrades are supported. macOS Big Sur installs already patched with other patchers, such as [Patched Sur](https://github.com/BenSova/Patched-Sur) or [bigmac](https://github.com/StarPlayrX/bigmac), cannot be used due to broken file integrity with APFS snapshots and SIP.

* You can, however, reinstall macOS with this patcher and retain your original data

Note 2: This fork supports patching to run macOS Big Sur through Tahoe on supported non-T2 Intel Macs. For older OSes, OpenCore may function, but support is not provided in this fork.

* For macOS Mojave and Catalina support, we recommend the use of [dosdude1's patchers](http://dosdude1.com)
* For Apple T2 Intel Macs dropped from macOS Tahoe, use [cook0001/T2-OCLP-RnD](https://github.com/cook0001/T2-OCLP-RnD) ([t2oclp.patchcraft.dev](https://t2oclp.patchcraft.dev/))

## System & OS Requirements

| Requirement | Supported / Recommended |
| :--- | :--- |
| Host OS (running the app) | OS X 10.10 Yosemite or newer (`macOS 10.12 Sierra` or newer recommended for downloading installers and building OpenCore) |
| Host OS (creating USB installers) | OS X 10.10+ for Big Sur and Monterey; OS X 10.11 El Capitan+ for Ventura; macOS 10.13 High Sierra+ for Sonoma, Sequoia, and Tahoe (Apple `createinstallmedia` limits) |
| Host OS (post-install root patching) | macOS 11 Big Sur or newer booted on the target Intel Mac, or offline from macOS Recovery using the OCPBP USB variant |
| Host CPU architecture | Universal2 (`x86_64` + `arm64`); Intel and Apple Silicon Macs can build external EFIs and USB installers for Intel targets |
| Target macOS (patching) | macOS 11 Big Sur, 12 Monterey, 13 Ventura, 14 Sonoma, 15 Sequoia, and 26 Tahoe (clean installs and upgrades only) |
| Target Mac hardware | Supported 2008 (Penryn) and newer non-T2 Intel Macs listed in [Supported Models](./docs/MODELS.md); Apple T2 Macs use [cook0001/T2-OCLP-RnD](https://github.com/cook0001/T2-OCLP-RnD), and PowerPC/Apple Silicon Macs cannot be patched |
| Target RAM | 3 GB minimum for macOS Sonoma and newer (4 GB+ recommended; 2 GB Macs cannot install or boot Sonoma+) |
| Host free disk space | At least 2x installer size (~30-35 GB free for Sequoia/Tahoe, ~25-30 GB for Big Sur-Sonoma) to download and extract `InstallAssistant.pkg` |
| USB flash drive | 32 GB or larger recommended for Sonoma, Sequoia, and Tahoe, and required for 3-partition OCPBP Recovery USBs (16 GB may fit Big Sur-Ventura) |
| Runtime dependencies | Pre-built `.pkg` / `.app` releases require no Python or Xcode Command Line Tools; running from source requires Python 3.6+ from [python.org](https://www.python.org/downloads/macos/) (Python 3.11 recommended) |

Notes:

* Update the target Mac to its latest natively supported macOS release before upgrading so BootROM firmware is current.
* Apple removed APFS Fusion Drive support in macOS Tahoe 26; split Fusion Drives onto a standalone SSD for Tahoe, or stay on macOS Sequoia 15 or earlier.
* When upgrading a Mac running macOS 10.12 Sierra or earlier to Sonoma, Sequoia, or Tahoe, either step through High Sierra 10.13+ / Monterey 12 first or create the USB installer on another Mac running High Sierra 10.13 or newer.
* On Macs with USB 1.1 internal input controllers (Penryn and select early models), an external USB 2.0 hub with a wired keyboard and mouse is required during macOS Ventura+ installation.

## Getting Started

For builds, release notes, and documentation specific to this fork:

* [OCLP PatchCraft Downloads & Notes](https://oclp.patchcraft.dev/)
* [OCPBP Offline Recovery Guide](https://ocpbp.patchcraft.dev/)
* [Upstream OpenCore Legacy Patcher Guide](https://dortania.github.io/OpenCore-Legacy-Patcher/) (general OCLP background; do not ask Dortania for support with this fork)

## Support

For issues, bug reports, or questions specific to builds from this independent fork, open an issue on [cook0001/OpenCore-Legacy-Patcher Issues](https://github.com/cook0001/OpenCore-Legacy-Patcher/issues) rather than contacting upstream Dortania or official upstream support channels. For Apple T2 Macs, open issues on [cook0001/T2-OCLP-RnD](https://github.com/cook0001/T2-OCLP-RnD/issues) instead.

This project is offered on an AS-IS basis with no guarantee of support. Community discussion and troubleshooting for PatchCraft builds are available on:

* [PatchCraft Discord](https://discord.gg/afNfHV9tks)
* [PatchCraft Diagnostics](https://diagnostics.patchcraft.dev/) (collect redacted diagnostic bundles for bug reports)

Optional support for PatchCraft development and build infrastructure is welcome via [GitHub Sponsors](https://github.com/sponsors/cook0001) or [Ko-fi](https://ko-fi.com/patchcraft).

## Running from source & Building

To run the project from source, see here: [Build and run from source](./SOURCE.md)

This repository builds two separate release variants from `main`:

* **Standard OCLP** (`OpenCore-Patcher.pkg`, `OpenCore-Patcher.app.zip`, `AutoPkg-Assets.pkg`): regular OpenCore Legacy Patcher without offline Recovery bundling.
* **OCPBP-bundled OCLP** (`OpenCore-Patcher-OCPBP.pkg`, `OpenCore-Patcher-OCPBP.app.zip`, `AutoPkg-Assets-OCPBP.pkg`, `ocpbp-macos-universal2.zip`): includes the 3-partition offline Recovery USB creator and standalone headless `ocpbp` CLI/TUI. For the full Recovery workflow guide and OCPBP progress updates, see [ocpbp.patchcraft.dev](https://ocpbp.patchcraft.dev/) and [docs/OCPBP-ARCHITECTURE.md](./docs/OCPBP-ARCHITECTURE.md).

```bash
# Standard OCLP build
python3 Build-Project.command --build-variant standard

# OCPBP-bundled OCLP + standalone ocpbp build
python3 Build-Project.command --build-variant ocpbp

# Build both variants
python3 Build-Project.command --build-variant all
```

To test the OCPBP GUI workflow directly when running from source:

```bash
OCLP_ENABLE_OCPBP=1 python3 OpenCore-Patcher-GUI.command
```

## Verifying Releases & Build Provenance

All pre-built releases from this fork are Apple Developer ID signed and notarized, include `SHA256SUMS.txt`, and CI-built releases include GitHub SLSA build provenance attestations tying every artifact to its exact public source commit and workflow run:

```bash
# 1. Verify SHA-256 checksums against SHA256SUMS.txt
shasum -a 256 -c --ignore-missing SHA256SUMS.txt

# 2. Verify installer (.pkg) Developer ID signature, Gatekeeper assessment & Apple notarization ticket
pkgutil --check-signature OpenCore-Patcher.pkg
spctl --assess --type install -vv OpenCore-Patcher.pkg
xcrun stapler validate OpenCore-Patcher.pkg

# 3. Verify standalone app (.app) signature, Gatekeeper assessment & Apple notarization ticket
codesign --verify --deep --strict --verbose=2 OpenCore-Patcher.app
spctl --assess --type execute -vv OpenCore-Patcher.app
xcrun stapler validate OpenCore-Patcher.app

# 4. Verify GitHub SLSA build provenance attestation (for CI-built releases)
gh attestation verify OpenCore-Patcher.pkg --repo cook0001/OpenCore-Legacy-Patcher
```

For `-OCPBP` builds, pass `OpenCore-Patcher-OCPBP.pkg` or the extracted `OpenCore-Patcher.app` in place of `OpenCore-Patcher.pkg`.

Automated third-party scanner tracking (including documented false positives and run logs): [Third-Party Scanner Transparency Log](https://github.com/cook0001/OpenCore-Legacy-Patcher/issues?q=is%3Aissue+label%3Abridgepatcher-watch).

## Credits

### Fork Maintainer

* [Daniel Cook (cook0001)](https://github.com/cook0001)
  * Maintainer of this independent fork ([cook0001/OpenCore-Legacy-Patcher](https://github.com/cook0001/OpenCore-Legacy-Patcher), [oclp.patchcraft.dev](https://oclp.patchcraft.dev/))
  * [OpenCore Post-Boot Patcher (OCPBP)](https://ocpbp.patchcraft.dev/) offline Recovery USB creator, headless Recovery CLI/TUI, and dual-variant build integration
  * Single-window wxPython GUI rework, HTTP download retry/resume, and updater lifecycle fixes
  * `MacPro6,1` EFI/GPU support, PCIe GPU bridge ACPI SSDT generation, `NVMeFix` `initActivePM` heap fix, and Broadwell IGC / Tahoe AMD GCN, Vega, and Navi root-patch fixes
  * Fusion Drive Tahoe warning, Windows shared ESP detection, single-partition GPT installer support, and interactive pending macOS update cleanup
  * Universal2 Apple Developer ID signing, notarization, SLSA build provenance, and cross-platform CI test suite

### Fork Contributors & Hardware Testers

* [Albert Steinhof](https://github.com/albert-steinhof) and [BridgePatcher](https://github.com/bridgepatcher/BridgePatcher) contributors (including [@borderxngel](https://github.com/borderxngel))
  * Selected non-T2 fixes ported under BSD 4-Clause: macOS 27+ KDK filtering, zero-patchset revert and SIP fallback handling, AppleDB catalog parse error handling and newest-first display, external-build 3rd Party NVMe power management, and Settings hardware gating
* [Christian Hick (@cphick-bridge)](https://github.com/cphick-bridge)
  * `AirPortAtheros40-Tahoe` 1.0.3 and `IO80211ElCap` 2.0.2 AR9380 Tahoe WPA2-PSK-SHA256, HT40, and roam/reconnect fixes
* [herb2k](https://github.com/herb2k/DASDBypass)
  * Reverse-engineering and fix analysis for the `AppleKeyStore-Tahoe` 1.3.0 Class C handle/selector fix
* [Sergio Vagni (@Giovagni)](https://github.com/Giovagni)
  * Haswell (`MacBookPro11,1`, Iris 5100) ANGLE Metal shader/compiler root-cause diagnosis ([chrome-oclp-gpu-fix](https://github.com/Giovagni/chrome-oclp-gpu-fix)) and `libAngleMetalCompat.dylib` hardware verification
* [@OKonnel](https://github.com/OKonnel)
  * NVIDIA Kepler (`iMac14,2`, GTX 780M, macOS `26.7.5`) hardware testing and Tahoe-vs-Catalina WebGL/shader benchmarking for `AngleMetalFixup`, `KeplerAIRFix`, and `KeplerFixup`

### Upstream OpenCore Legacy Patcher Contributors

* [Acidanthera](https://github.com/Acidanthera)
  * OpenCorePkg, as well as many of the core kexts and tools
* [DhinakG](https://github.com/DhinakG)
  * Main co-author
* [Khronokernel](https://github.com/Khronokernel)
  * Main co-author
* [Ausdauersportler](https://github.com/Ausdauersportler)
  * iMacs Metal GPUs Upgrade Patch set and documentation
  * Great amounts of help with debugging, and code suggestions
* [vit9696](https://github.com/vit9696)
  * Endless amount of help troubleshooting, determining fixes and writing patches
* [EduCovas](https://github.com/covasedu)
  * macOS Tahoe patch set
  * [non-Metal patch set](https://github.com/moraea/non-metal-frameworks) for nVidia Tesla/Fermi/Maxwell/Pascal, AMD TeraScale 1/2, and Intel Core 1st/2nd Generation GPUs
  * [3802 Metal patch set](https://github.com/moraea/misc-patches/tree/main/3802-Metal-15) and [MetallibSupportPkg](https://github.com/dortania/MetallibSupportPkg) for nVidia Kepler and Intel Core 3rd/4th Generation GPUs
  * Metal bundle patches and shims for [nVidia Kepler](https://github.com/moraea/misc-patches/tree/main/Kepler%2013%2B), [AMD GCN 1 - 4](https://github.com/moraea/misc-patches/tree/main/GCN%2013%2B), and [AMD GCN 5 (Vega)](https://github.com/moraea/misc-patches/tree/main/vega%2013%2B)
  * [IOSurface offset patches](https://github.com/moraea/misc-patches/tree/main/Sonoma%2014.4%20IOSurface) for nVidia Kepler, AMD GCN 1 - 5, and Intel Core 3rd - 6th Generation GPUs
  * [legacy Wi-Fi patch set](https://github.com/moraea/unsupported-wifi-patches) restores functionality for Wi-Fi cards in all 2007 - 2017 models
  * [T1 patch set](https://github.com/moraea/misc-patches/tree/main/T1-Patch) restores Touch ID, Apple Pay, and other secure functionality in 2016 - 2017 models
  * AppleGVA downgrade for accelerated video decoding on 2012 - 2016 models
  * OpenCL and OpenGL downgrade for AMD GCN
  * [USB 1 patch](https://github.com/moraea/misc-patches/tree/main/IOUSBHostFamily-14.4)
* [ASentientHedgehog](https://github.com/moosethegoose2213)
  * [non-Metal patch set](https://github.com/moraea/non-metal-frameworks) for nVidia Tesla/Fermi/Maxwell/Pascal, AMD TeraScale 1/2, and Intel Core 1st/2nd Generation GPUs
* [ASentientBot](https://github.com/ASentientBot)
  * macOS Tahoe patch set
  * 3802 MTLCompiler, 31001 MTLCompiler, T1, WiFi patch sets
  * [dsce](https://github.com/moraea/dsce) and [shared code](https://github.com/moraea/moraea-common) used by some other patches
* [cdf](https://github.com/cdf)
  * Mac Pro on OpenCore Patch set and documentation
  * [Innie](https://github.com/cdf/Innie) and [NightShiftEnabler](https://github.com/cdf/NightShiftEnabler)
* [Syncretic](https://forums.macrumors.com/members/syncretic.1173816/)
  * [AAAMouSSE](https://forums.macrumors.com/threads/mp3-1-others-sse-4-2-emulation-to-enable-amd-metal-driver.2206682/), [telemetrap](https://forums.macrumors.com/threads/mp3-1-others-sse-4-2-emulation-to-enable-amd-metal-driver.2206682/post-28447707) and [SurPlus](https://github.com/reenigneorcim/SurPlus)
* [dosdude1](https://github.com/dosdude1)
  * Main author of the [original GUI](https://github.com/dortania/OCLP-GUI)
  * Development of previous patchers, laying out much of what needs to be patched
* [parrotgeek1](https://github.com/parrotgeek1)
  * [VMM Patch Set](https://github.com/dortania/OpenCore-Legacy-Patcher/blob/4a8f61a01da72b38a4b2250386cc4b497a31a839/payloads/Config/config.plist#L1222-L1281)
* [BarryKN](https://github.com/BarryKN)
  * Development of previous patchers, laying out much of what needs to be patched
* [mario_bros_tech](https://github.com/mariobrostech) and the rest of the Unsupported Mac Discord
  * Catalyst that started OpenCore Legacy Patcher
* [arter97](https://github.com/arter97/)
  * [SimpleMSR](https://github.com/arter97/SimpleMSR/) to disable firmware throttling in Nehalem+ MacBooks without batteries
* [Mr.Macintosh](https://mrmacintosh.com)
  * Endless hours helping architect and troubleshoot many portions of the project
* [flagers](https://github.com/flagersgit)
  * Aid with Nvidia Web Driver research and development
  * [non-Metal patch set](https://github.com/moraea/non-metal-frameworks) for nVidia Tesla/Fermi/Maxwell/Pascal, AMD TeraScale 1/2, and Intel Core 1st/2nd Generation GPUs
  * [Metal bundle interposer](https://github.com/moraea/misc-patches/tree/main/sequoia%2031001%20interposer) for AMD GCN 1 - 5 and Intel Core 5th/6th Generation GPUs
  * LegacyRVPL, SnapshotIsKill, etc. to aid in rapid testing and development
* [joevt](https://github.com/joevt)
  * [FixPCIeLinkrate](https://github.com/joevt/joevtApps)
* [Jazzzny](https://github.com/Jazzzny)
  * Research and various contributions to the project
  * UEFI Legacy XHCI research and development
  * NVIDIA OpenCL research and development
  * `MacBook5,2` research and development
    * LegacyKeyboardInjector
  * Pre-Ivy Bridge Aquantia Ethernet Patch
  * Non-Metal Photo Booth Patch for Monterey+
  * GUI and Backend Development
    * Updater UI
    * macOS Downloader UI
    * Downloader UI
    * USB Top Case probing
    * Developer root patching
  * Vaulting implementation
  * macOS 15 3802 Helios Research
  * UEFI bootx64.efi research
  * universal2 build research
  * Various documentation contributions
* [crystall1nedev](https://github.com/crystall1nedev)
  * Various patcher and PatcherSupportPkg contributions
* Amazing users who've graciously donate hardware:
  * [JohnD](https://forums.macrumors.com/members/johnd.53633/) - 2013 Mac Pro
  * [SpiGAndromeda](https://github.com/SpiGAndromeda) - AMD Vega 64
  * [turbomacs](https://github.com/turbomacs) - 2014 5k iMac
  * [vinaypundith](https://forums.macrumors.com/members/vinaypundith.1212357/) - MacBook7,1
   * [ThatStella7922](https://github.com/ThatStella7922) - 2017 13" MacBook Pro (A1708)
  * zephar - 2008 Mac Pro
  * jazo97 - 2011 15" MacBook Pro
  * And others (reach out if we forgot you!)
* MacRumors and Unsupported Mac Communities
  * Endless testing and reporting issues
* Apple
  * for macOS and many of the kexts, frameworks and other binaries we reimplemented into newer OSes
