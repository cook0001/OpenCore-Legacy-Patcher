"""
gui_strings.py: Centralized user-facing UI strings for localization readiness
"""


APP_NAME = "OpenCore Legacy Patcher"

NAV = {
    "return_main": "Return to Main Menu",
    "back": "Back",
    "close": "Close",
    "cancel": "Cancel",
    "refresh": "Refresh",
    "copy_log": "Copy Log",
    "copied_log": "Copied!",
    "reveal_log": "Reveal Log",
}

MAIN_MENU = {
    "build_title": "Build and Install OpenCore",
    "build_desc": "Build an OpenCore configuration and\ninstall it to an internal or USB drive.",
    "installer_title": "Create macOS Installer",
    "installer_desc": "Download macOS or flash an existing\ninstaller onto a USB drive.",
    "patch_title": "Post-Install Root Patch",
    "patch_desc": "Install hardware drivers and root\npatches after macOS installation.",
    "help_title": "Help & Resources",
    "help_desc": "Guides, troubleshooting docs, and\ncommunity support links.",
    "settings": "Settings",
    "credits": "Credits",
    "unsupported_config_title": "Unsupported Configuration Detected!",
    "unsupported_config_msg": (
        "This Mac is booting OpenCore built for a different model ({build_model}).\n\n"
        "Configs are tailored per model and should not be reused across different Macs.\n\n"
        "Please build and install a new OpenCore config, then reboot."
    ),
    "post_update_title": "Update Successful!",
    "post_update_msg": (
        "OpenCore Legacy Patcher has been updated to {version}.\n\n"
        "Would you like to update OpenCore and your root volume patches?"
    ),
    "update_available_title": "A new version of OpenCore Legacy Patcher is available!",
    "update_available_desc": "Version {new_version} is available (currently running {current_version}). Would you like to update?",
    "changelog_unavailable": "## Unable to fetch changelog\n\nPlease check the GitHub release page for details.",
    "dismiss": "Dismiss",
    "skip_version": "Skip This Version",
    "view_github": "View on GitHub",
    "download_install": "Download and Install",
    "update_badge": "Update Available: v{version}",
    "check_updates_menu": "&Check for Updates...",
    "settings_menu": "&Settings...\tCtrl+,",
    "reveal_log_menu": "&Reveal Log File\tCtrl+L",
    "quit_menu": "&Quit OpenCore Legacy Patcher\tCtrl+Q",
    "settings_busy_msg": "Cannot open Settings while {reason} is in progress.",
    "up_to_date_title": "No Updates Available",
    "up_to_date_msg": "OpenCore Legacy Patcher {version} is up to date.",
    "special_build_update_msg": "Special builds ({version}) do not receive automatic updates.",
    "update_check_failed_title": "Update Check Failed",
    "update_check_failed_msg": "Unable to check for updates right now.\n\nPlease check your internet connection or try again later.",
    "update_check_busy_msg": "Cannot check for updates while {reason} is in progress.",
    "welcome_title": "Welcome",
    "credits_title": "Credits",
}

ABOUT = {
    "title": "About",
    "tagline": "Written by Mac hobbyists dedicated to keeping\nolder Macs out of landfills.",
}

HELP = {
    "title": "Help & Support Resources",
    "subtitle": "Guides and community resources for OpenCore Legacy Patcher:",
    "official_guide": "Official Guide",
    "ocpbp_guide": "Offline Recovery Guide (OCPBP)",
    "phone_support": "Official Phone Support",
    "discord": "Community Discord Server",
}

DOWNLOAD = {
    "title": "Downloading: {item}",
    "preparing": "Preparing download...",
    "cancel_title": "Cancel Download",
    "cancel_msg": "Are you sure you want to cancel this download?",
    "failed_msg": "Download failed:\n{error}",
}

BUILD = {
    "title": "Build and Install OpenCore",
    "install_button": "Install OpenCore to Disk",
    "error_title": "Error Building OpenCore",
    "error_msg": "An error occurred while building OpenCore.",
    "done_title": "OpenCore Build Complete",
    "done_msg": "Would you like to install the built OpenCore configuration to a disk now?",
    "install_now": "Install to Disk",
    "view_log": "View Build Log",
}

INSTALL_OC = {
    "title": "Install OpenCore",
    "fetching_disks": "Scanning local disks...",
    "select_disk": "Select a target disk to install OpenCore onto:",
    "gpt_note": "Missing a disk? Ensure it is GUID/GPT partitioned with a FAT32 EFI partition.",
    "booted_note": "Marked disk (*): Currently booted OpenCore drive.",
    "no_disks": "No eligible GPT/FAT32 disks found.",
    "search_again": "Scan Disks Again",
    "volumes_title": "Select EFI Partition on {disk}",
    "installing_title": "Installing OpenCore to {partition}",
    "update_patches_msg": "OpenCore has finished installing to disk.\n\nWould you like to update your root patches next? This will require a reboot.",
    "reboot_msg": "OpenCore has finished installing to disk.\n\nReboot, hold the Option key, and choose EFI Boot / OpenCore.\n\nWould you like to reboot now?",
    "eject_msg": "OpenCore has finished installing to disk.\n\nYou can eject the drive, insert it into the {model}, reboot holding Option, and select EFI Boot.",
    "windows_esp_title": "Windows Boot Loader Detected",
    "windows_esp_msg": (
        "Partition {partition} already contains a Windows EFI bootloader "
        "(EFI/Microsoft/Boot/bootmgfw.efi).\n\n"
        "Sharing an EFI partition with Windows can cause boot conflicts when using "
        "macOS Startup Disk, Windows Boot Camp Control Panel, or Windows Update.\n\n"
        "For dual-boot setups, create a separate 200 MB MS-DOS (FAT) partition in Disk Utility "
        "(for example, named OPENCORE) and install OpenCore there instead.\n\n"
        "Do you still want to install OpenCore onto {partition}?"
    ),
    "windows_esp_boot_efi_note": (
        "\n\nNote: boot_efi mode is enabled and will overwrite EFI/BOOT/BOOTx64.efi on this partition."
    ),
}

SYS_PATCH = {
    "display_title": "Post-Install Root Patch",
    "fetching": "Detecting applicable patches for this Mac...",
    "available": "Applicable root patches for your system:",
    "none_required": "No root patches are required for this system.",
    "already_installed": "All applicable root patches are already installed.",
    "cannot_patch": "Root patching is currently blocked:",
    "last_patched": "Root volume last patched:",
    "start_button": "Start Root Patching",
    "revert_button": "Revert Root Patches",
    "patching_title": "Installing Root Patches",
    "reverting_title": "Reverting Root Patches",
    "will_patch": "Applying the following patches:",
    "reverting_desc": "Reverting root volume to the last sealed APFS snapshot...",
    "no_new_reboot": "No new root patch updates are required.\n\nWould you like to reboot to apply your updated OpenCore build?",
    "pending_update_title": "Pending macOS Update Detected",
    "pending_update_msg": (
        "Root patching cannot continue because a pending macOS update "
        "({found_version} {found_build}) is staged over the current system "
        "({expected_version} {expected_build}).\n\n"
        "Would you like to clear the pending update so root patching can continue?\n\n"
        "You can reinstall the macOS update later through System Settings."
    ),
    "pending_update_msg_generic": (
        "Root patching cannot continue because a pending macOS update "
        "is blocking the root volume.\n\n"
        "Would you like to clear the pending update so root patching can continue?\n\n"
        "You can reinstall the macOS update later through System Settings."
    ),
    "pending_update_clear_btn": "Clear Pending Update",
    "pending_update_reboot_msg": (
        "The pending macOS update was cleared and the root volume is scheduled "
        "to revert on the next reboot.\n\n"
        "Reboot now, then run Post-Install Root Patch again?"
    ),
}

INSTALLER = {
    "choice_title": "Create macOS Installer",
    "download_btn": "Download macOS Installer",
    "existing_btn": "Use Existing macOS Installer",
    "fetching_catalog": "Fetching available macOS installers...",
    "catalog_title": "Select macOS Installer to Download",
    "copy_link": "Copy Link",
    "copied_msg": "Download link copied to clipboard.",
    "show_older": "Show Older / Beta Versions",
    "extracting_title": "Extracting macOS Installer",
    "extracting_desc": "Extracting InstallAssistant.pkg... This may take several minutes.",
    "extract_ok": "Successfully extracted macOS installer.",
    "extract_fail": "Failed to extract macOS installer.",
    "cancel_after_step1": "Cancel After Step 1",
    "cancel_after_step1_pending": "Will Cancel After Step 1",
    "cancel_step1_msg": (
        "Flashing the macOS installer runs as root via Apple's createinstallmedia tool and cannot be aborted mid-write without leaving the USB drive partially erased.\n\n"
        "Cancel automatically after Step 1 finishes (skipping autopatching assets and validation)?"
    ),
    "cancel_step23_msg": "Are you sure you want to cancel installer preparation?\n\nAny in-progress download, copy, or validation will stop immediately.",
    "cancelled_title": "Installer Creation Cancelled",
    "cancelled_msg": "Installer preparation was cancelled before completion.",
    "flash_prompt_title": "Create macOS Installer?",
    "flash_prompt_msg": "Finished extracting the installer. Would you like to flash it to a USB drive now?",
    "fetching_local": "Scanning /Applications for macOS installers...",
    "select_local": "Select a local macOS Installer:",
    "no_local": "No macOS installers found in /Applications.",
    "fetching_usb": "Scanning local disks...",
    "select_usb": "Select target USB or external drive:",
    "no_usb": "No eligible USB or external disks found.",
    "rescan_usb": "Rescan Disks",
    "select_target_title": "Select Target on {disk}",
    "erase_disk_btn": "Erase Entire Disk: {disk} ({size})",
    "erase_disk_ocpbp_btn": "Erase Entire Disk (OCPBP 3-Partition): {disk} ({size})",
    "or_select_partition": "Or erase a single existing GPT partition (keeps EFI and other partitions):",
    "no_efi_note": "Note: This disk has no EFI partition. Install OpenCore on another drive or erase the entire disk.",
    "partition_ocpbp_note": "Single-partition mode creates a standard installer (OCPBP 3-partition layout requires erasing the entire disk).",
    "ocpbp_checkbox": "Build OCPBP USB (3-partition offline Recovery patcher)",
    "ocpbp_fit_note": "Creates EFI + OCLP-Installer ({installer_size}) + OCPBP offline payload volume.",
    "ocpbp_small_note": "Requires ~{required_size}+ USB drive for 3-partition layout (smaller drives use standard installer).",
    "tahoe_fusion_title": "Fusion Drive Not Supported in macOS Tahoe",
    "tahoe_fusion_msg": (
        "A Fusion Drive was detected on this Mac. Apple removed APFS Fusion Drive support "
        "in macOS Tahoe 26, so Fusion containers cannot be mounted and appear as split drives.\n\n"
        "To install macOS Tahoe, back up your data, split the Fusion Drive, and install onto a "
        "standalone SSD, or use macOS Sequoia 15 to keep your Fusion Drive intact."
    ),
}

SETTINGS = {
    "title": "Settings",
    "target_model": "Target Model",
    "target_model_desc": "Overrides the Mac model used for builds.",
    "reset_btn": "Reset Settings",
    "rebuild_btn": "Rebuild OpenCore",
    "reset_confirm_title": "Reset Settings?",
    "reset_confirm_msg": "Reset all OpenCore Legacy Patcher settings back to defaults?\n\nThis removes saved overrides in /Users/Shared/.com.dortania.opencore-legacy-patcher.plist.",
    "reset_error_msg": "Failed to reset settings file. Check permissions on /Users/Shared/.com.dortania.opencore-legacy-patcher.plist.",
    "rebuild_prompt_title": "Rebuild OpenCore?",
    "rebuild_prompt_msg": "OpenCore build settings were modified.\n\nWould you like to apply these settings and rebuild OpenCore now?",
}
