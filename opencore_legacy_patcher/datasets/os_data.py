"""
os_data.py: OS Version Data
"""

import enum
import re


class os_data(enum.IntEnum):
    # OS Versions, Based off Major Kernel Version
    cheetah =       4 # Actually 1.3.1
    puma =          5
    jaguar =        6
    panther =       7
    tiger =         8
    leopard =       9
    snow_leopard =  10
    lion =          11
    mountain_lion = 12
    mavericks =     13
    yosemite =      14
    el_capitan =    15
    sierra =        16
    high_sierra =   17
    mojave =        18
    catalina =      19
    big_sur =       20
    monterey =      21
    ventura =       22
    sonoma =        23
    sequoia =       24
    tahoe =         25
    max_os =        99


class os_conversion:

    def os_to_kernel(os: str) -> int:
        """
        Convert OS version to major XNU version

        Parameters:
            os (str): OS version

        Returns:
            int: Major XNU version
        """
        if os.startswith("10."):
            return (int(os.split(".")[1]) + 4)
        major = int(os.split(".")[0])
        if major >= 26:
            return major - 1
        return major + 9


    def os_to_kernel_minor(os_version: str) -> int:
        """
        Convert OS version string to minor XNU version when direct kernel
        metadata is unavailable.
        """
        parts = os_version.split(".")
        if os_version.startswith("10."):
            return int(parts[2]) if len(parts) > 2 else 0

        major = int(parts[0])
        os_minor = int(parts[1]) if len(parts) > 1 else 0
        os_patch = int(parts[2]) if len(parts) > 2 else 0

        if major == 11:
            if os_minor == 0:
                return 1 if os_patch >= 1 else 0
            return min(os_minor + 1, 6)
        if major in (12, 13):
            return min(os_minor + 1, 6)
        return min(os_minor, 6)


    def kernel_to_os(kernel: int) -> str:
        """
        Convert major XNU version to OS version

        Parameters:
            kernel (int): Major XNU version

        Returns:
            str: OS version
        """
        if kernel >= os_data.tahoe:
            return str(kernel + 1)
        if kernel >= os_data.big_sur:
            return str((kernel - 9))
        else:
            return str((f"10.{kernel - 4}"))


    def is_os_newer(source_major: int, source_minor: int, target_major: int, target_minor: int) -> bool:
        """
        Check if OS version 1 is newer than OS version 2

        Parameters:
            source_major (int): Major XNU version of OS version 1
            source_minor (int): Minor XNU version of OS version 1
            target_major (int): Major XNU version of OS version 2
            target_minor (int): Minor XNU version of OS version 2

        Returns:
            bool: True if OS version 1 is newer than OS version 2
        """
        if source_major < target_major:
            return True
        elif source_major == target_major:
            if source_minor < target_minor:
                return True
            else:
                return False
        return False


    def convert_kernel_to_marketing_name(kernel: int) -> str:
        """
        Convert major XNU version to Marketing name

        Parameters:
            kernel (int): Major XNU version

        Returns:
            str: Marketing name of OS
        """
        try:
            # Find os_data enum name
            os_name = os_data(kernel).name

            # Remove "_" from the string
            os_name = os_name.replace("_", " ")

            # Upper case the first letter of each word
            os_name = os_name.title()
        except ValueError:
            # Handle cases where no enum value exists
            # Pass kernel_to_os() as a substitute for a proper OS name
            os_name = os_conversion.kernel_to_os(kernel)

        return os_name


    def convert_marketing_name_to_kernel(marketing_name: str) -> int:
        """
        Convert Marketing Name to major XNU version

        Parameters:
            marketing_name (str): Marketing Name of OS

        Returns:
            int: Major XNU version
        """
        try:
            # Find os_data enum value
            os_kernel = os_data[marketing_name.lower().replace(" ", "_")]
        except KeyError:
            os_kernel = 0

        return int(os_kernel)


    def find_largest_build(build_array: list) -> str:
        """
        Find the newest version within an array of versions
        These builds will have both numbers and letters in the version
        ex:
        [
            "22A5295i",
            "22A5266r",
            "22A5286j",
            "22A5295h",
        ]
        """
        if not build_array:
            return ""

        build_re = re.compile(r"^(\d+)([A-Za-z]+)(\d+)([A-Za-z]*)$")

        def _sort_key(build: str):
            match = build_re.match(str(build))
            if match:
                return (1, int(match.group(1)), match.group(2), int(match.group(3)), match.group(4))
            return (0, 0, "", 0, str(build))

        return max(build_array, key=_sort_key)