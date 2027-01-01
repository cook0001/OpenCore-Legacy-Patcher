# OpenCore Legacy Patcher License

This patcher is made of multiple external applications and kexts from different people and organizations. See each component for its licensing:

* BSD 4-Clause License
  * [OpenCore Legacy Patcher](../LICENSE.txt) (upstream Copyright (c) 2020-2025 Dhinak G, Mykola Grymalyuk, and individual contributors; fork modifications Copyright (c) 2026 Daniel Cook (`cook0001`))
  * Selected non-T2 fixes ported from [BridgePatcher](https://github.com/bridgepatcher/BridgePatcher/blob/main/LICENSE.txt) (Copyright (c) 2026 Albert Steinhof and BridgePatcher contributors; full notice and disclaimer in [LICENSE.txt](../LICENSE.txt))
* BSD 3-Clause "New" or "Revised" License
  * [OpenCorePkg](https://github.com/acidanthera/OpenCorePkg/blob/master/LICENSE.txt)
  * [Lilu](https://github.com/acidanthera/Lilu/blob/master/LICENSE.txt) (bundled with PatchCraft fork fixes by Daniel Cook (`cook0001`))
  * [WhateverGreen](https://github.com/acidanthera/WhateverGreen/blob/master/LICENSE.txt)
  * [AppleALC](https://github.com/acidanthera/AppleALC/blob/master/LICENSE.txt) (including `1.6.3-Jazzzny` legacy codec build)
  * [AirportBrcmFixup](https://github.com/acidanthera/AirportBrcmFixup/blob/master/LICENSE.txt)
  * [CPUFriend](https://github.com/acidanthera/CPUFriend/blob/master/LICENSE)
  * [CryptexFixup](https://github.com/acidanthera/CryptexFixup/blob/master/LICENSE.txt)
  * [DebugEnhancer](https://github.com/acidanthera/DebugEnhancer/blob/master/LICENSE.txt)
  * [RestrictEvents](https://github.com/acidanthera/RestrictEvents/blob/master/LICENSE.txt)
  * [FeatureUnlock](https://github.com/acidanthera/FeatureUnlock/blob/master/LICENSE.txt)
  * [RSRHelper](https://github.com/khronokernel/RSRHelper/blob/main/LICENSE)
  * [Innie](https://github.com/cdf/Innie/blob/master/LICENSE.txt)
  * [CoreTrustAnchor](https://github.com/cook0001/LegacyMacKexts/blob/main/LICENSE) (and `PatchCraftAnchor`, Copyright (c) 2026 Daniel Cook (`cook0001`))
  * [AngleMetalFixup](https://github.com/cook0001/LegacyMacKexts/blob/main/LICENSE) (and `libAngleMetalCompat.dylib`, Copyright (c) 2026 Daniel Cook (`cook0001`))
  * [KeplerFixup](https://github.com/cook0001/LegacyMacKexts/blob/main/LICENSE) (Copyright (c) 2026 Daniel Cook (`cook0001`))
  * [GCN31001Compat.dylib](https://github.com/cook0001/PatcherSupportPkg/tree/master/src/GCN31001Compat) (Copyright (c) 2026 Daniel Cook (`cook0001`))
* BSD 2-Clause License
  * [SimpleMSR](https://github.com/arter97/SimpleMSR/blob/master/LICENSE) (Copyright (c) 2018 Juhyung Park / `arter97`)
* GPL 2.0
  * [BlueToolFixup (BrcmPatchRAM)](https://github.com/acidanthera/BrcmPatchRAM/blob/master/LICENSE.txt)
  * [NVMeFix](https://github.com/acidanthera/NVMeFix/blob/master/LICENSE.txt) (BSD 3-Clause wrapper + Linux kernel GPL 2.0 components; bundled with `1.1.3-PMFix` fork fixes by Daniel Cook (`cook0001`))
* Apache License 2.0
  * [OpenSSL](https://github.com/openssl/openssl/blob/master/LICENSE.txt) (`payloads/Tools/CreateVault/openssl`, OpenSSL 3.1.3)
* All rights reserved to respective authors / project-specific notices
  * [AAAMouSSE](https://forums.macrumors.com/threads/mp3-1-others-sse-4-2-emulation-to-enable-amd-metal-driver.2206682/) - Syncretic
  * [telemetrap](https://forums.macrumors.com/threads/mp3-1-others-sse-4-2-emulation-to-enable-amd-metal-driver.2206682/post-28447707) - Syncretic
  * [SurPlus](https://github.com/reenigneorcim/SurPlus) - Syncretic
  * [VMM Patch Set](https://github.com/dortania/OpenCore-Legacy-Patcher/blob/4a8f61a01da72b38a4b2250386cc4b497a31a839/payloads/Config/config.plist#L1222-L1281) - parrotgeek1
  * [AMDGPUWakeHandler](https://github.com/blackgate/AMDGPUWakeHandler) - blackgate
  * [FixPCIeLinkRate](https://github.com/joevt/joevtApps) - joevt
  * AMFIPass - Dhinak G
  * AutoPkgInstaller - Mykola Grymalyuk
  * CSLVFixup - Dortania
  * [KDKlessWorkaround](https://github.com/flagersgit/KDKlessWorkaround) - flagers
  * LegacyWiFiCompat - Dortania / PatchCraft
  * `AirPortAtheros40-Tahoe` 1.0.3 & `IO80211ElCap` 2.0.2 AR9380 Tahoe patches - Christian Hick (`cphick-bridge`)
  * `AppleKeyStore-Tahoe` 1.3.0 Class C handle/selector fix analysis - [herb2k/DASDBypass](https://github.com/herb2k/DASDBypass)
  * [PatcherSupportPkg (PatchCraft fork)](https://github.com/cook0001/PatcherSupportPkg/blob/master/LICENSE.txt) - Apple Inc., ASentientBot, dosdude1, Khronokernel, Dortania contributors, and PatchCraft fork additions
  * Apple Binaries - Apple Inc.
  * All other patches - respective authors

The remaining files within the OpenCore Legacy Patcher repository are distributed under the [BSD 4-Clause license](../LICENSE.txt).
