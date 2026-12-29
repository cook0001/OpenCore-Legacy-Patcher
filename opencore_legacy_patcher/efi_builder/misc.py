"""
misc.py: Class for handling Misc Patches, invocation from build.py
"""

import re
import shutil
import logging
import binascii

from pathlib import Path

from . import support, usb_map

from .. import constants

from ..support import generate_smbios
from ..detections import device_probe

from ..datasets import (
    model_array,
    smbios_data,
    cpu_data,
    os_data
)


class BuildMiscellaneous:
    """
    Build Library for Miscellaneous Hardware and Software Support

    Invoke from build.py
    """

    _ANGLE_T2_MODELS = frozenset({
        "MacBookAir8,1", "MacBookAir8,2", "MacBookAir9,1",
        "MacBookPro15,1", "MacBookPro15,2", "MacBookPro15,3", "MacBookPro15,4",
        "MacBookPro16,1", "MacBookPro16,2", "MacBookPro16,3", "MacBookPro16,4",
        "MacPro7,1", "Macmini8,1", "iMac20,1", "iMac20,2", "iMacPro1,1",
    })

    _ANGLE_MIN_MODELS = {
        "MacBookAir": (8, 1),
        "MacBookPro": (13, 1),
        "MacBook":    (9, 1),
        "Macmini":    (8, 1),
        "iMac":       (17, 1),
        "iMacPro":    (1, 1),
    }

    _ANGLE_METAL_GPU_ARCHS = (
        device_probe.Intel.Archs.Ivy_Bridge,
        device_probe.Intel.Archs.Haswell,
        device_probe.Intel.Archs.Broadwell,
        device_probe.Intel.Archs.Skylake,
        device_probe.Intel.Archs.Kaby_Lake,
        device_probe.Intel.Archs.Coffee_Lake,
        device_probe.Intel.Archs.Comet_Lake,
        device_probe.Intel.Archs.Ice_Lake,
        device_probe.NVIDIA.Archs.Kepler,
        device_probe.AMD.Archs.Legacy_GCN_7000,
        device_probe.AMD.Archs.Legacy_GCN_8000,
        device_probe.AMD.Archs.Legacy_GCN_9000,
        device_probe.AMD.Archs.Polaris,
        device_probe.AMD.Archs.Polaris_Spoof,
        device_probe.AMD.Archs.Vega,
        device_probe.AMD.Archs.Navi,
    )

    def __init__(self, model: str, global_constants: constants.Constants, config: dict) -> None:
        self.model: str = model
        self.config: dict = config
        self.constants: constants.Constants = global_constants
        self.computer: device_probe.Computer = self.constants.computer

        self._build()


    def _build(self) -> None:
        """
        Kick off Misc Build Process
        """

        self._feature_unlock_handling()
        self._restrict_events_handling()
        self._angle_metal_fixup_handling()
        self._firewire_handling()
        self._topcase_handling()
        self._thunderbolt_handling()
        self._webcam_handling()
        self._usb_handling()
        self._debug_handling()
        self._cpu_friend_handling()
        self._general_oc_handling()
        self._t1_handling()


    def _feature_unlock_handling(self) -> None:
        """
        FeatureUnlock Handler
        """

        if self.constants.fu_status is False:
            return

        if not self.model in smbios_data.smbios_dictionary:
            return

        if smbios_data.smbios_dictionary[self.model]["Max OS Supported"] >= os_data.os_data.sonoma:
            return

        support.BuildSupport(self.model, self.constants, self.config).enable_kext("FeatureUnlock.kext", self.constants.featureunlock_version, self.constants.featureunlock_path)
        if self.constants.fu_arguments is not None and self.constants.fu_arguments != "":
            logging.info(f"- Adding additional FeatureUnlock args: {self.constants.fu_arguments}")
            self.config["NVRAM"]["Add"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"]["boot-args"] += self.constants.fu_arguments


    def _restrict_events_handling(self) -> None:
        """
        RestrictEvents Handler
        """

        block_args = ",".join(self._re_generate_block_arguments())
        patch_args = ",".join(self._re_generate_patch_arguments())

        if block_args != "":
            logging.info(f"- Setting RestrictEvents block arguments: {block_args}")
            support.BuildSupport(self.model, self.constants, self.config).enable_kext("RestrictEvents.kext", self.constants.restrictevents_version, self.constants.restrictevents_path)
            self.config["NVRAM"]["Add"]["4D1FDA02-38C7-4A6A-9CC6-4BCCA8B30102"]["revblock"] = block_args

        if block_args != "" and patch_args == "":
            # Disable unneeded Userspace patching (cs_validate_page is quite expensive)
            patch_args = "none"

        if patch_args != "":
            logging.info(f"- Setting RestrictEvents patch arguments: {patch_args}")
            support.BuildSupport(self.model, self.constants, self.config).enable_kext("RestrictEvents.kext", self.constants.restrictevents_version, self.constants.restrictevents_path)
            self.config["NVRAM"]["Add"]["4D1FDA02-38C7-4A6A-9CC6-4BCCA8B30102"]["revpatch"] = patch_args

        if support.BuildSupport(self.model, self.constants, self.config).get_kext_by_bundle_path("RestrictEvents.kext")["Enabled"] is False:
            # Ensure this is done at the end so all previous RestrictEvents patches are applied
            # RestrictEvents and EFICheckDisabler will conflict if both are injected
            support.BuildSupport(self.model, self.constants, self.config).enable_kext("EFICheckDisabler.kext", "", self.constants.efi_disabler_path)


    def _re_generate_block_arguments(self) -> list:
        """
        Generate RestrictEvents block arguments

        Returns:
            list: RestrictEvents block arguments
        """

        re_block_args = []

        # Resolve GMUX switching in Big Sur+
        if self.model in ["MacBookPro6,1", "MacBookPro6,2", "MacBookPro9,1", "MacBookPro10,1"]:
            re_block_args.append("gmux")

        # Resolve memory error reporting on MacPro7,1 SMBIOS
        if self.model in model_array.MacPro:
            logging.info("- Disabling memory error reporting")
            re_block_args.append("pci")

        # Resolve mediaanalysisd crashing on 3802 GPUs
        # Applicable for systems that are the primary iCloud Photos library host, with large amounts of unprocessed faces
        if self.constants.disable_mediaanalysisd is True:
            logging.info("- Disabling mediaanalysisd")
            re_block_args.append("media")

        return re_block_args


    def _re_generate_patch_arguments(self) -> list:
        """
        Generate RestrictEvents patch arguments

        Returns:
            list: Patch arguments
        """

        re_patch_args = []

        # Alternative approach to the kern.hv_vmm_present patch
        # Dynamically sets the property to 1 if software update/installer is detected
        # Always enabled in installers/recovery environments
        if self.constants.allow_oc_everywhere is False and (self.constants.serial_settings == "None" or self.constants.secure_status is False):
            re_patch_args.append("sbvmm")

        # Resolve CoreGraphics.framework crashing on Ivy Bridge in macOS 13.3+
        # Ref: https://github.com/acidanthera/RestrictEvents/pull/12
        if smbios_data.smbios_dictionary[self.model]["CPU Generation"] == cpu_data.CPUGen.ivy_bridge.value:
            logging.info("- Fixing CoreGraphics support on Ivy Bridge")
            re_patch_args.append("f16c")

        # Patch AVX hardcoding in JavaScriptCore
        if smbios_data.smbios_dictionary[self.model]["CPU Generation"] < cpu_data.CPUGen.sandy_bridge.value:
            logging.info("- Fixing AVX hardcoding in JavaScriptCore")
            re_patch_args.append("jsc")

        # Resolve PCI UI reporting on MacPro7,1 SMBIOS spoofs
        if self.model in model_array.MacPro and self.constants.serial_settings != "None":
            logging.info("- Fixing PCI UI reporting on MacPro7,1 SMBIOS")
            re_patch_args.append("pci")

        return re_patch_args


    def _angle_metal_fixup_handling(self) -> None:
        """
        Enable AngleMetalFixup.kext when the boot SMBIOS falls under ANGLE's
        pre-2016 Metal blacklist on a non-T2 Metal-capable Mac.
        """
        host_is_t2 = (
            not self.constants.custom_model
            and self.computer is not None
            and getattr(self.computer, "real_model", None) in self._ANGLE_T2_MODELS
        )
        if self.model not in self._ANGLE_T2_MODELS and not host_is_t2:
            effective_model = self._effective_smbios_model()
            if (
                effective_model not in self._ANGLE_T2_MODELS
                and self._has_metal_gpu()
                and self._is_angle_blacklisted_smbios(effective_model)
            ):
                logging.info(f"- Enabling AngleMetalFixup for ANGLE Metal SMBIOS gating ({effective_model})")
                support.BuildSupport(self.model, self.constants, self.config).enable_kext(
                    "AngleMetalFixup.kext",
                    self.constants.anglemetalfixup_version,
                    self.constants.anglemetalfixup_path,
                )


    def _effective_smbios_model(self) -> str:
        """
        Determine the SMBIOS model identifier presented to macOS at boot
        """
        if self.constants.allow_oc_everywhere is True and self.constants.allow_native_spoofs is False:
            if not (self.constants.custom_serial_number != "" and self.constants.custom_board_serial_number != ""):
                return self.model

        if self.constants.serial_settings == "Minimal":
            return self.model

        if self.constants.serial_settings == "None":
            if self.constants.custom_serial_number != "" and self.constants.custom_board_serial_number != "":
                if self.constants.override_smbios != "Default":
                    return self.constants.override_smbios
            return self.model

        if self.constants.override_smbios != "Default":
            return self.constants.override_smbios

        if self.constants.allow_native_spoofs is True:
            return self.model

        return generate_smbios.set_smbios_model_spoof(self.model)


    @classmethod
    def _is_angle_blacklisted_smbios(cls, model: str) -> bool:
        """
        Check whether a model falls below ANGLE's minimum Metal SMBIOS table
        Ref: ANGLE src/common/apple_platform_utils.mm (IsMetalRendererAvailable)
        """
        match = re.match(r"^([A-Za-z]+)(\d+),(\d+)", model or "")
        if not match:
            return False
        prefix = match.group(1)
        if prefix not in cls._ANGLE_MIN_MODELS:
            return False
        return (int(match.group(2)), int(match.group(3))) < cls._ANGLE_MIN_MODELS[prefix]


    def _has_metal_gpu(self) -> bool:
        """
        Check whether the target hardware has a Metal-capable GPU
        """
        if self.constants.metal_build is True:
            return True

        if not self.constants.custom_model and self.computer and getattr(self.computer, "gpus", None):
            return any(gpu.arch in self._ANGLE_METAL_GPU_ARCHS for gpu in self.computer.gpus)

        model_info = smbios_data.smbios_dictionary.get(self.model, {})
        stock_gpus = model_info.get("Stock GPUs", [])
        return any(arch in self._ANGLE_METAL_GPU_ARCHS for arch in stock_gpus)


    def _cpu_friend_handling(self) -> None:
        """
        CPUFriend Handler
        """

        if self.constants.allow_oc_everywhere is False and self.model not in model_array.NoCPUFriendData and self.constants.disallow_cpufriend is False and self.constants.serial_settings != "None":
            support.BuildSupport(self.model, self.constants, self.config).enable_kext("CPUFriend.kext", self.constants.cpufriend_version, self.constants.cpufriend_path)

            # CPUFriendDataProvider handling
            pp_map_path = Path(self.constants.platform_plugin_plist_path) / Path(f"{self.model}/Info.plist")
            if not pp_map_path.exists():
                raise Exception(f"{pp_map_path} does not exist!!! Please file an issue stating file is missing for {self.model}.")
            Path(self.constants.pp_kext_folder).mkdir()
            Path(self.constants.pp_contents_folder).mkdir()
            shutil.copy(pp_map_path, self.constants.pp_contents_folder)
            support.BuildSupport(self.model, self.constants, self.config).get_kext_by_bundle_path("CPUFriendDataProvider.kext")["Enabled"] = True


    def _firewire_handling(self) -> None:
        """
        FireWire Handler
        """

        if self.constants.firewire_boot is False:
            return
        if generate_smbios.check_firewire(self.model) is False:
            return

        # Enable FireWire Boot Support
        # Applicable for both native FireWire and Thunderbolt to FireWire adapters
        logging.info("- Enabling FireWire Boot Support")
        support.BuildSupport(self.model, self.constants, self.config).enable_kext("IOFireWireFamily.kext", self.constants.fw_kext, self.constants.fw_family_path)
        support.BuildSupport(self.model, self.constants, self.config).enable_kext("IOFireWireSBP2.kext", self.constants.fw_kext, self.constants.fw_sbp2_path)
        support.BuildSupport(self.model, self.constants, self.config).enable_kext("IOFireWireSerialBusProtocolTransport.kext", self.constants.fw_kext, self.constants.fw_bus_path)
        support.BuildSupport(self.model, self.constants, self.config).get_kext_by_bundle_path("IOFireWireFamily.kext/Contents/PlugIns/AppleFWOHCI.kext")["Enabled"] = True


    def _topcase_handling(self) -> None:
        """
        USB/SPI Top Case Handler
        """

        # macOS 14.4 Beta 1 strips SPI-based top case support for Broadwell through Kaby Lake MacBooks (and MacBookAir6,x)
        if self.model.startswith("MacBook") and self.model in smbios_data.smbios_dictionary:
            if self.model.startswith("MacBookAir6") or (cpu_data.CPUGen.broadwell <= smbios_data.smbios_dictionary[self.model]["CPU Generation"] <= cpu_data.CPUGen.kaby_lake):
                logging.info("- Enabling SPI-based top case support")
                support.BuildSupport(self.model, self.constants, self.config).enable_kext("AppleHSSPISupport.kext", self.constants.apple_spi_version, self.constants.apple_spi_path)
                support.BuildSupport(self.model, self.constants, self.config).enable_kext("AppleHSSPIHIDDriver.kext", self.constants.apple_spi_hid_version, self.constants.apple_spi_hid_path)
                support.BuildSupport(self.model, self.constants, self.config).enable_kext("AppleTopCaseInjector.kext", self.constants.topcase_inj_version, self.constants.top_case_inj_path)


        #On-device probing
        if not self.constants.custom_model and self.computer.internal_keyboard_type and self.computer.trackpad_type:

            support.BuildSupport(self.model, self.constants, self.config).enable_kext("AppleUSBTopCase.kext", self.constants.topcase_version, self.constants.top_case_path)
            support.BuildSupport(self.model, self.constants, self.config).get_kext_by_bundle_path("AppleUSBTopCase.kext/Contents/PlugIns/AppleUSBTCButtons.kext")["Enabled"] = True
            support.BuildSupport(self.model, self.constants, self.config).get_kext_by_bundle_path("AppleUSBTopCase.kext/Contents/PlugIns/AppleUSBTCKeyboard.kext")["Enabled"] = True
            support.BuildSupport(self.model, self.constants, self.config).get_kext_by_bundle_path("AppleUSBTopCase.kext/Contents/PlugIns/AppleUSBTCKeyEventDriver.kext")["Enabled"] = True

            if self.computer.trackpad_type:
                support.BuildSupport(self.model, self.constants, self.config).get_item_by_kv(self.config["Kernel"]["Patch"], "Comment", "IOHIDFamily USB topcase panic")["Enabled"] = True

            if self.computer.internal_keyboard_type == "Legacy":
                support.BuildSupport(self.model, self.constants, self.config).enable_kext("LegacyKeyboardInjector.kext", self.constants.legacy_keyboard, self.constants.legacy_keyboard_path)
            if self.computer.trackpad_type == "Legacy":
                support.BuildSupport(self.model, self.constants, self.config).enable_kext("AppleUSBTrackpad.kext", self.constants.apple_trackpad, self.constants.apple_trackpad_path)
            elif self.computer.trackpad_type == "Modern":
                support.BuildSupport(self.model, self.constants, self.config).enable_kext("AppleUSBMultitouch.kext", self.constants.multitouch_version, self.constants.multitouch_path)

        #Predefined fallback
        else:
            # Multi Touch Top Case support for macOS Ventura+
            if smbios_data.smbios_dictionary[self.model]["CPU Generation"] < cpu_data.CPUGen.skylake.value:
                if self.model.startswith("MacBook"):
                    # These units got the Force Touch top case, so ignore them
                    if self.model not in ["MacBookPro11,4", "MacBookPro11,5", "MacBookPro12,1", "MacBook8,1"]:
                        support.BuildSupport(self.model, self.constants, self.config).enable_kext("AppleUSBTopCase.kext", self.constants.topcase_version, self.constants.top_case_path)
                        support.BuildSupport(self.model, self.constants, self.config).get_kext_by_bundle_path("AppleUSBTopCase.kext/Contents/PlugIns/AppleUSBTCButtons.kext")["Enabled"] = True
                        support.BuildSupport(self.model, self.constants, self.config).get_kext_by_bundle_path("AppleUSBTopCase.kext/Contents/PlugIns/AppleUSBTCKeyboard.kext")["Enabled"] = True
                        support.BuildSupport(self.model, self.constants, self.config).get_kext_by_bundle_path("AppleUSBTopCase.kext/Contents/PlugIns/AppleUSBTCKeyEventDriver.kext")["Enabled"] = True
                        support.BuildSupport(self.model, self.constants, self.config).enable_kext("AppleUSBMultitouch.kext", self.constants.multitouch_version, self.constants.multitouch_path)

                        support.BuildSupport(self.model, self.constants, self.config).get_item_by_kv(self.config["Kernel"]["Patch"], "Comment", "IOHIDFamily USB topcase panic")["Enabled"] = True

            # Two-finger Top Case support for macOS High Sierra+
            if self.model in ["MacBook4,1", "MacBook5,2"]:
                support.BuildSupport(self.model, self.constants, self.config).enable_kext("AppleUSBTrackpad.kext", self.constants.apple_trackpad, self.constants.apple_trackpad_path) # Also requires AppleUSBTopCase.kext
                support.BuildSupport(self.model, self.constants, self.config).enable_kext("LegacyKeyboardInjector.kext", self.constants.legacy_keyboard, self.constants.legacy_keyboard_path) # Inject legacy personalities into AppleUSBTCKeyboard and AppleUSBTCKeyEventDriver
                
                support.BuildSupport(self.model, self.constants, self.config).get_item_by_kv(self.config["Kernel"]["Patch"], "Comment", "IOHIDFamily USB topcase panic")["Enabled"] = True


    def _thunderbolt_handling(self) -> None:
        """
        Thunderbolt Handler
        """

        if self.constants.disable_tb is True and self.model in ["MacBookPro11,1", "MacBookPro11,2", "MacBookPro11,3", "MacBookPro11,4", "MacBookPro11,5"]:
            logging.info("- Disabling 2013-2014 laptop Thunderbolt Controller")
            if self.model in ["MacBookPro11,3", "MacBookPro11,5"]:
                # 15" dGPU models: IOACPIPlane:/_SB/PCI0@0/PEG1@10001/UPSB@0/DSB0@0/NHI0@0
                tb_device_path = "PciRoot(0x0)/Pci(0x1,0x1)/Pci(0x0,0x0)/Pci(0x0,0x0)/Pci(0x0,0x0)"
            else:
                # 13" and 15" iGPU 2013-2014 models: IOACPIPlane:/_SB/PCI0@0/P0P2@10000/UPSB@0/DSB0@0/NHI0@0
                tb_device_path = "PciRoot(0x0)/Pci(0x1,0x0)/Pci(0x0,0x0)/Pci(0x0,0x0)/Pci(0x0,0x0)"

            self.config["DeviceProperties"]["Add"][tb_device_path] = {"class-code": binascii.unhexlify("FFFFFFFF"), "device-id": binascii.unhexlify("FFFF0000")}


    def _webcam_handling(self) -> None:
        """
        iSight Handler
        """
        if self.model in smbios_data.smbios_dictionary:
            if "Legacy iSight" in smbios_data.smbios_dictionary[self.model]:
                if smbios_data.smbios_dictionary[self.model]["Legacy iSight"] is True:
                    support.BuildSupport(self.model, self.constants, self.config).enable_kext("LegacyUSBVideoSupport.kext", self.constants.apple_isight_version, self.constants.apple_isight_path)

        if not self.constants.custom_model:
            if self.constants.computer.pcie_webcam is True:
                support.BuildSupport(self.model, self.constants, self.config).enable_kext("AppleCameraInterface.kext", self.constants.apple_camera_version, self.constants.apple_camera_path)
        else:
            if self.model.startswith("MacBook") and self.model in smbios_data.smbios_dictionary:
                if cpu_data.CPUGen.haswell <= smbios_data.smbios_dictionary[self.model]["CPU Generation"] <= cpu_data.CPUGen.kaby_lake:
                    support.BuildSupport(self.model, self.constants, self.config).enable_kext("AppleCameraInterface.kext", self.constants.apple_camera_version, self.constants.apple_camera_path)


    def _usb_handling(self) -> None:
        """
        USB Handler
        """

        usb_map.BuildUSBMap(self.model, self.constants, self.config)

        if self.model == "MacPro6,1":
            self._macpro61_fl1100_handling()

        # Add UHCI/OHCI drivers
        # All Penryn Macs lack an internal USB hub to route USB 1.1 devices to the EHCI controller
        # And MacPro4,1, MacPro5,1 and Xserve3,1 are the only post-Penryn Macs that lack an internal USB hub
        # - Ref: https://techcommunity.microsoft.com/t5/microsoft-usb-blog/reasons-to-avoid-companion-controllers/ba-p/270710
        #
        # To be paired for usb11.py's 'Legacy USB 1.1' patchset
        #
        # Note: With macOS 14.1, injection of these kexts causes a panic.
        #       To avoid this, a MaxKernel is configured with XNU 23.0.0 (macOS 14.0).
        #       Additionally sys_patch.py stack will now patches the bins onto disk for 14.1+.
        #       Reason for keeping the dual logic is due to potential conflicts of in-cache vs injection if we start
        #       patching pre-14.1 hosts.
        if (
            smbios_data.smbios_dictionary[self.model]["CPU Generation"] <= cpu_data.CPUGen.penryn.value or \
            self.model in ["MacPro4,1", "MacPro5,1", "Xserve3,1"]
        ):
            logging.info("- Adding UHCI/OHCI USB support")
            shutil.copy(self.constants.apple_usb_11_injector_path, self.constants.kexts_path)
            support.BuildSupport(self.model, self.constants, self.config).get_kext_by_bundle_path("USB1.1-Injector.kext/Contents/PlugIns/AppleUSBOHCI.kext")["Enabled"] = True
            support.BuildSupport(self.model, self.constants, self.config).get_kext_by_bundle_path("USB1.1-Injector.kext/Contents/PlugIns/AppleUSBOHCIPCI.kext")["Enabled"] = True
            support.BuildSupport(self.model, self.constants, self.config).get_kext_by_bundle_path("USB1.1-Injector.kext/Contents/PlugIns/AppleUSBUHCI.kext")["Enabled"] = True
            support.BuildSupport(self.model, self.constants, self.config).get_kext_by_bundle_path("USB1.1-Injector.kext/Contents/PlugIns/AppleUSBUHCIPCI.kext")["Enabled"] = True


    def _macpro61_fl1100_handling(self) -> None:
        """
        MacPro6,1 Fresco Logic FL1100 (XHC1) stability handler.

        Disables ASPM L0s/L1 across the full PEG0@1 -> BR00@0 (PLX PEX8723
        upstream) -> BR13@1 (PLX downstream) -> XHC1@0 (FL1100) chain, skips
        rematch hardware resets on child detach, and disables xHCI runtime D3
        so the PLX switch port and FL1100 do not drop off PCIe (0xFFFF) into
        IOPCIDeviceDeadOnRestore.
        """

        logging.info("- Applying MacPro6,1 FL1100 USB 3.0 link and power quirks")
        peg0_path = "PciRoot(0x0)/Pci(0x1,0x0)"
        br00_path = f"{peg0_path}/Pci(0x0,0x0)"
        br13_path = f"{br00_path}/Pci(0x1,0x0)"
        xhc1_path = f"{br13_path}/Pci(0x0,0x0)"

        add_props = self.config["DeviceProperties"]["Add"]
        aspm_disable = binascii.unhexlify("00000000")
        for path in (peg0_path, br00_path, br13_path):
            add_props.setdefault(path, {})["pci-aspm-default"] = aspm_disable
        add_props.setdefault(xhc1_path, {}).update({
            "pci-aspm-default": aspm_disable,
            "pci-skip-rematch-reset": binascii.unhexlify("01000000"),
        })

        nvram_boot = self.config["NVRAM"]["Add"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"]
        boot_args = nvram_boot.get("boot-args", "")
        if not any(arg == "usb-no-rtd3" or arg.startswith("usb-no-rtd3=") for arg in boot_args.split()):
            nvram_boot["boot-args"] = f"{boot_args} usb-no-rtd3=1".strip()


    def _debug_handling(self) -> None:
        """
        Debug Handler for OpenCorePkg and Kernel Space
        """

        if self.constants.minimal_logging is True:
            if self.constants.opencore_debug is False:
                logging.info("- Enabling minimal OpenCore logging (AppleDebug/ApplePanic off, Target=0)")
                self.config["Misc"]["Debug"]["AppleDebug"] = False
                self.config["Misc"]["Debug"]["ApplePanic"] = False
                self.config["Misc"]["Debug"]["Target"] = 0
            if self.constants.kext_debug is False:
                nvram_boot = self.config["NVRAM"]["Add"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"]
                boot_args = [arg for arg in nvram_boot.get("boot-args", "").split() if arg != "keepsyms=1"]
                nvram_boot["boot-args"] = " ".join(boot_args)

        if self.constants.verbose_debug is True:
            logging.info("- Enabling Verbose boot")
            self.config["NVRAM"]["Add"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"]["boot-args"] += " -v"

        if self.constants.kext_debug is True:
            logging.info("- Enabling DEBUG Kexts")
            self.config["NVRAM"]["Add"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"]["boot-args"] += " -liludbgall liludump=90"
            # Disabled due to macOS Monterey crashing shortly after kernel init
            # Use DebugEnhancer.kext instead
            # self.config["NVRAM"]["Add"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"]["boot-args"] += " msgbuf=1048576"
            support.BuildSupport(self.model, self.constants, self.config).enable_kext("DebugEnhancer.kext", self.constants.debugenhancer_version, self.constants.debugenhancer_path)

        if self.constants.opencore_debug is True:
            logging.info("- Enabling DEBUG OpenCore")
            self.config["Misc"]["Debug"]["Target"] = 0x43
            self.config["Misc"]["Debug"]["DisplayLevel"] = 0x80000042


    def _general_oc_handling(self) -> None:
        """
        General OpenCorePkg Handler
        """

        logging.info("- Adding OpenCanopy GUI")
        shutil.copy(self.constants.gui_path, self.constants.oc_folder)
        support.BuildSupport(self.model, self.constants, self.config).get_efi_binary_by_path("OpenCanopy.efi", "UEFI", "Drivers")["Enabled"] = True
        support.BuildSupport(self.model, self.constants, self.config).get_efi_binary_by_path("OpenRuntime.efi", "UEFI", "Drivers")["Enabled"] = True
        support.BuildSupport(self.model, self.constants, self.config).get_efi_binary_by_path("OpenLinuxBoot.efi", "UEFI", "Drivers")["Enabled"] = True
        support.BuildSupport(self.model, self.constants, self.config).get_efi_binary_by_path("ResetNvramEntry.efi", "UEFI", "Drivers")["Enabled"] = True

        if self.constants.showpicker is False:
            logging.info("- Hiding OpenCore picker")
            self.config["Misc"]["Boot"]["ShowPicker"] = False

        if self.constants.oc_timeout != 5:
            logging.info(f"- Setting custom OpenCore picker timeout to {self.constants.oc_timeout} seconds")
            self.config["Misc"]["Boot"]["Timeout"] = self.constants.oc_timeout

        if self.constants.vault is True:
            logging.info("- Setting Vault configuration")
            self.config["Misc"]["Security"]["Vault"] = "Secure"

    def _t1_handling(self) -> None:
        """
        T1 Security Chip Handler
        """
        if self.model not in ["MacBookPro13,2", "MacBookPro13,3", "MacBookPro14,2", "MacBookPro14,3"]:
            return

        logging.info("- Enabling T1 Security Chip support")

        support.BuildSupport(self.model, self.constants, self.config).get_item_by_kv(self.config["Kernel"]["Block"], "Identifier", "com.apple.driver.AppleSSE")["Enabled"] = True
        support.BuildSupport(self.model, self.constants, self.config).get_item_by_kv(self.config["Kernel"]["Block"], "Identifier", "com.apple.driver.AppleKeyStore")["Enabled"] = True
        support.BuildSupport(self.model, self.constants, self.config).get_item_by_kv(self.config["Kernel"]["Block"], "Identifier", "com.apple.driver.AppleCredentialManager")["Enabled"] = True

        support.BuildSupport(self.model, self.constants, self.config).enable_kext("corecrypto_T1.kext", self.constants.t1_corecrypto_version, self.constants.t1_corecrypto_path)
        support.BuildSupport(self.model, self.constants, self.config).enable_kext("AppleSSE.kext", self.constants.t1_sse_version, self.constants.t1_sse_path)
        support.BuildSupport(self.model, self.constants, self.config).enable_kext("AppleKeyStore.kext", self.constants.t1_key_store_version, self.constants.t1_key_store_path)
        support.BuildSupport(self.model, self.constants, self.config).enable_kext("AppleKeyStore-Tahoe.kext", self.constants.t1_key_store_tahoe_version, self.constants.t1_key_store_tahoe_path)
        support.BuildSupport(self.model, self.constants, self.config).enable_kext("AppleCredentialManager.kext", self.constants.t1_credential_version, self.constants.t1_credential_path)
        support.BuildSupport(self.model, self.constants, self.config).enable_kext("KernelRelayHost.kext", self.constants.kernel_relay_version, self.constants.kernel_relay_path)

        # AppleKeyStore-Tahoe 1.3.0 (Ventura 13.6 base) Tahoe ABI fixes:
        # - Route booted APFS volume handle (-6) to local SKS instead of T1 sepOS
        # - Accept Tahoe 5-scalar sel 0x0c (unlock_bag) and 12-scalar sel 0x0f (change_secret) inputs
        # - Pad sel 0x39 (remote_peer_get_state) 4-key DER dicts with pub/pkcv for Apple Watch Auto Unlock
        # - Emit lock-state notification after successful unlock_the_device (fixes grey widgets after long lock)
        if self.constants.t1_key_store_tahoe_version == "1.3.0":
            aks_patch_comments = (
                "Route AppleKeyStore-Tahoe 1.3.0 booted volume (-6) in get_device_state to local SKS",
                "Route AppleKeyStore-Tahoe 1.3.0 booted volume (-6) in get_device_state_gated to local SKS",
                "Route AppleKeyStore-Tahoe 1.3.0 booted volume (-6) in change_lock_state to local SKS",
                "Allow AppleKeyStore-Tahoe 1.3.0 sel 0x0c (unlock_bag) Tahoe 5-scalar input",
                "Allow AppleKeyStore-Tahoe 1.3.0 sel 0x0f (change_secret) Tahoe 12-scalar input",
                "Pad AppleKeyStore-Tahoe 1.3.0 sel 0x39 (remote_peer_get_state) Tahoe DER hook",
                "Pad AppleKeyStore-Tahoe 1.3.0 sel 0x39 (remote_peer_get_state) Tahoe DER helper",
                "Notify lock state change after AppleKeyStore-Tahoe 1.3.0 unlock_the_device",
            )
            enabled_count = 0
            for comment in aks_patch_comments:
                aks_patch = support.BuildSupport.get_item_by_kv(self.config["Kernel"]["Patch"], "Comment", comment)
                if aks_patch:
                    aks_patch["Enabled"] = True
                    enabled_count += 1
            if enabled_count:
                logging.info(f"- Enabled {enabled_count} AppleKeyStore-Tahoe 1.3.0 compatibility patches")

        # AppleCredentialManager 1.0.0 (Ventura 13.6 base) rejects Tahoe param 0x0e
        # (1-byte transport encryption version) in T208Emu_InterceptCommand -> _checkParameter() with -3.
        if self.constants.t1_credential_version == "1.0.0":
            acm_patch = support.BuildSupport.get_item_by_kv(
                self.config["Kernel"]["Patch"],
                "Comment",
                "Allow AppleCredentialManager 1.0.0 Tahoe param 0x0e (transport encryption version)",
            )
            if acm_patch:
                acm_patch["Enabled"] = True
                logging.info("- Enabled AppleCredentialManager 1.0.0 Tahoe param 0x0e compatibility patch")
