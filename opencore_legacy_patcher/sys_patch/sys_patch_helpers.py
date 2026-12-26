"""
sys_patch_helpers.py: Additional support functions for sys_patch.py
"""

import hashlib
import os
import shlex
import shutil
import struct
import logging
import plistlib
import tempfile
import subprocess

from typing import Optional, Union
from pathlib import Path
from datetime import datetime

from .. import constants

from ..datasets import os_data
from ..volume   import generate_copy_arguments

from ..support import (
    generate_smbios,
    subprocess_wrapper
)


class SysPatchHelpers:
    """
    Library of helper functions for sys_patch.py and related libraries
    """

    def __init__(self, global_constants: constants.Constants):
        self.constants: constants.Constants = global_constants
        self.last_generated_plist_path: Optional[Path] = None


    @staticmethod
    def target_scope_execute_command(
        process: str,
        target_data_mount: Optional[Union[str, Path]] = None,
        as_root: bool = True,
    ) -> Union[str, list[str]]:
        """
        Rewrite PatchType.EXECUTE command arguments so host paths like
        '/Library/...' or '/private/...' operate against `target_data_mount`
        when patching offline.
        """
        if not target_data_mount or str(target_data_mount) in ("", "/"):
            return process.split(" ") if as_root else process

        data_root = Path(target_data_mount)
        tokens = shlex.split(process)
        rewritten: list[str] = []
        for token in tokens:
            if token.startswith("/Library/") or token.startswith("/private/"):
                rewritten.append(str(data_root / token.lstrip("/")))
            else:
                rewritten.append(token)
        return rewritten


    def run_execute_command(
        self,
        process: str,
        as_root: bool = True,
        target_data_mount: Optional[Union[str, Path]] = None,
    ) -> None:
        is_offline = bool(target_data_mount and str(target_data_mount) not in ("", "/"))
        scoped = self.target_scope_execute_command(process, target_data_mount=target_data_mount, as_root=as_root)

        if is_offline and isinstance(scoped, list):
            # Ensure parent directory exists when running `defaults write <path> ...`
            if len(scoped) >= 3 and os.path.basename(scoped[0]) == "defaults" and scoped[1] == "write" and scoped[2].startswith("/"):
                domain_parent = Path(scoped[2]).parent
                if not domain_parent.exists():
                    subprocess_wrapper.run_as_root(["/bin/mkdir", "-p", str(domain_parent)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

            if as_root:
                logging.info(f"- Running Process as Root:\n{' '.join(shlex.quote(x) for x in scoped)}")
                subprocess_wrapper.run_as_root_and_verify(scoped, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            else:
                logging.info(f"- Running Process:\n{' '.join(shlex.quote(x) for x in scoped)}")
                subprocess_wrapper.run_and_verify(scoped, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            return

        if as_root:
            logging.info(f"- Running Process as Root:\n{process}")
            subprocess_wrapper.run_as_root_and_verify(scoped, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        else:
            logging.info(f"- Running Process:\n{process}")
            subprocess_wrapper.run_and_verify(scoped, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, shell=True)


    def snb_board_id_patch(self, source_files_path: str):
        """
        Patch AppleIntelSNBGraphicsFB.kext to support unsupported Board IDs

        AppleIntelSNBGraphicsFB hard codes the supported Board IDs for Sandy Bridge iGPUs
        Because of this, the kext errors out on unsupported systems
        This function simply patches in a supported Board ID, using 'determine_best_board_id_for_sandy()'
        to supplement the ideal Board ID

        Parameters:
            source_files_path (str): Path to the source files

        """

        source_files_path = str(source_files_path)

        if self.constants.computer.reported_board_id in self.constants.sandy_board_id_stock:
            return

        logging.info(f"Found unsupported Board ID {self.constants.computer.reported_board_id}, performing AppleIntelSNBGraphicsFB bin patching")

        board_to_patch = generate_smbios.determine_best_board_id_for_sandy(self.constants.computer.reported_board_id, self.constants.computer.gpus)
        logging.info(f"Replacing {board_to_patch} with {self.constants.computer.reported_board_id}")

        board_to_patch_hex = bytes.fromhex(board_to_patch.encode('utf-8').hex())
        reported_board_hex = bytes.fromhex(self.constants.computer.reported_board_id.encode('utf-8').hex())

        if len(board_to_patch_hex) > len(reported_board_hex):
            # Pad the reported Board ID with zeros to match the length of the board to patch
            reported_board_hex = reported_board_hex + bytes(len(board_to_patch_hex) - len(reported_board_hex))
        elif len(board_to_patch_hex) < len(reported_board_hex):
            logging.info(f"Error: Board ID {self.constants.computer.reported_board_id} is longer than {board_to_patch}")
            raise Exception("Host's Board ID is longer than the kext's Board ID, cannot patch!!!")

        path = source_files_path + "/10.13.6/System/Library/Extensions/AppleIntelSNBGraphicsFB.kext/Contents/MacOS/AppleIntelSNBGraphicsFB"
        if not Path(path).exists():
            logging.info(f"Error: Could not find {path}")
            raise Exception("Failed to find AppleIntelSNBGraphicsFB.kext, cannot patch!!!")

        with open(path, 'rb') as f:
            data = f.read()
        data = data.replace(board_to_patch_hex, reported_board_hex)
        with open(path, 'wb') as f:
            f.write(data)


    @staticmethod
    def _macho_code_directory_info(data: Union[bytes, bytearray]) -> Optional[tuple[int, bytes]]:
        """
        Inspect an embedded 64-bit Mach-O LC_CODE_SIGNATURE and return
        (cd_flags, cdhash_20) for the SHA-256 CodeDirectory (falling back to
        the primary slot 0 CodeDirectory if no SHA-256 slot is present).
        Returns None if no valid CodeDirectory is present.
        """
        if len(data) < 32:
            return None

        magic, _, _, _, ncmds, _, _, _ = struct.unpack_from("<IIIIIIII", data, 0)
        if magic != 0xFEEDFACF:
            return None

        dataoff = 0
        datasize = 0
        off = 32
        for _ in range(ncmds):
            if off + 8 > len(data):
                return None
            cmd, cmdsize = struct.unpack_from("<II", data, off)
            if cmdsize < 8 or off + cmdsize > len(data):
                return None
            if cmd == 0x1D and cmdsize >= 16:  # LC_CODE_SIGNATURE
                dataoff, datasize = struct.unpack_from("<II", data, off + 8)
                break
            off += cmdsize

        if dataoff == 0 or datasize < 12 or dataoff + datasize > len(data):
            return None

        sb_end = dataoff + datasize
        sb_magic, _, sb_count = struct.unpack_from(">III", data, dataoff)
        if sb_magic != 0xFADE0CC0 or dataoff + 12 + sb_count * 8 > sb_end:
            return None

        fallback: Optional[tuple[int, bytes]] = None
        for idx in range(sb_count):
            slot_type, slot_off = struct.unpack_from(">II", data, dataoff + 12 + idx * 8)
            if slot_type not in (0, 0x1000):
                continue
            cd_start = dataoff + slot_off
            if cd_start + 40 > sb_end:
                continue
            cd_magic, cd_length, _, cd_flags = struct.unpack_from(">IIII", data, cd_start)
            if cd_magic != 0xFADE0C02 or cd_length < 40 or cd_start + cd_length > sb_end:
                continue
            hash_type = data[cd_start + 37]
            cd_blob = bytes(data[cd_start:cd_start + cd_length])
            if hash_type == 2:
                return (cd_flags, hashlib.sha256(cd_blob).digest()[:20])
            if fallback is None and hash_type == 1:
                fallback = (cd_flags, hashlib.sha1(cd_blob).digest())

        return fallback


    @classmethod
    def _macho_is_adhoc_signed(cls, target: Union[Path, bytes, bytearray]) -> bool:
        """
        Return True if the 64-bit Mach-O has an embedded CodeDirectory with
        CS_ADHOC (0x2) set.
        """
        data = target.read_bytes() if isinstance(target, Path) else target
        info = cls._macho_code_directory_info(data)
        return bool(info is not None and (info[0] & 0x2) != 0)


    @staticmethod
    def _adhoc_resign_macho(data: bytearray, identifier: str, bundle_root: Optional[Path] = None) -> None:
        """
        Rebuilds an embedded Mach-O 64-bit LC_CODE_SIGNATURE in place with an
        ad-hoc SHA-256 CodeDirectory, avoiding external codesign_allocate / CLT
        dependencies when binary-patching userspace libraries.
        """
        if len(data) < 32:
            raise Exception("Binary too small to be a 64-bit Mach-O")

        magic, _, _, filetype, ncmds, _, _, _ = struct.unpack_from("<IIIIIIII", data, 0)
        if magic != 0xFEEDFACF:
            raise Exception(f"Unsupported Mach-O magic: 0x{magic:x}")

        dataoff = 0
        datasize = 0
        exec_seg_base = 0
        exec_seg_limit = 0
        off = 32
        for _ in range(ncmds):
            if off + 8 > len(data):
                break
            cmd, cmdsize = struct.unpack_from("<II", data, off)
            if cmdsize < 8 or off + cmdsize > len(data):
                raise Exception(f"Invalid Mach-O load command size at offset 0x{off:x}")
            if cmd == 0x19 and cmdsize >= 56:  # LC_SEGMENT_64
                if data[off + 8:off + 24].split(b"\x00", 1)[0] == b"__TEXT":
                    exec_seg_base, exec_seg_limit = struct.unpack_from("<QQ", data, off + 40)
            elif cmd == 0x1D:  # LC_CODE_SIGNATURE
                dataoff, datasize = struct.unpack_from("<II", data, off + 8)
            off += cmdsize

        if dataoff == 0 or datasize == 0 or dataoff + datasize > len(data):
            raise Exception("Failed to locate LC_CODE_SIGNATURE in Mach-O binary")

        special_hashes = b""
        n_special_slots = 0
        if bundle_root is not None:
            info_plist = bundle_root / "Contents/Info.plist"
            code_resources = bundle_root / "Contents/_CodeSignature/CodeResources"
            if info_plist.is_file() and code_resources.is_file():
                # Special slots precede slot 0 in order -3 (CodeResources), -2 (Requirements), -1 (Info.plist)
                special_hashes = (
                    hashlib.sha256(code_resources.read_bytes()).digest()
                    + bytes(32)
                    + hashlib.sha256(info_plist.read_bytes()).digest()
                )
                n_special_slots = 3

        exec_seg_flags = 0x1 if filetype == 0x2 else 0x0  # CS_EXECSEG_MAIN_BINARY for MH_EXECUTE

        page_size = 4096
        ident_bytes = identifier.encode("utf-8") + b"\x00"
        n_code_slots = (dataoff + page_size - 1) // page_size
        cd_fmt = ">9I4B4I4Q"
        cd_header_size = struct.calcsize(cd_fmt)
        hash_offset = cd_header_size + len(ident_bytes) + len(special_hashes)
        cd_length = hash_offset + n_code_slots * 32
        sb_header_size = 20  # CS_SuperBlob (12B) + 1 CS_BlobIndex (8B)
        sb_length = sb_header_size + cd_length

        if sb_length > datasize:
            raise Exception(f"Ad-hoc CodeSignature ({sb_length}B) exceeds LC_CODE_SIGNATURE allocation ({datasize}B)")

        cd_header = struct.pack(
            cd_fmt,
            0xFADE0C02,       # CSMAGIC_CODEDIRECTORY
            cd_length,
            0x20400,          # version
            0x2,              # CS_ADHOC
            hash_offset,
            cd_header_size,   # identOffset
            n_special_slots,  # nSpecialSlots
            n_code_slots,
            dataoff,          # codeLimit
            32,               # hashSize (SHA-256)
            2,                # kSecCodeSignatureHashSHA256
            0,                # platform
            12,               # pageSize (log2(4096))
            0, 0, 0, 0,       # spare2, scatterOffset, teamOffset, spare3
            0,                # codeLimit64
            exec_seg_base,
            exec_seg_limit,
            exec_seg_flags,
        )
        view = memoryview(data)
        hashes = b"".join(
            hashlib.sha256(view[pos:min(pos + page_size, dataoff)]).digest()
            for pos in range(0, dataoff, page_size)
        )
        view.release()

        superblob = b"".join([
            struct.pack(">IIIII", 0xFADE0CC0, sb_length, 1, 0, sb_header_size),
            cd_header,
            ident_bytes,
            special_hashes,
            hashes,
        ])
        data[dataoff:dataoff + datasize] = superblob.ljust(datasize, b"\x00")


    def bdw_igc_patch(self, source_files_path: Union[str, Path], bundle_version: str = "12.7.6") -> bool:
        """
        Apply Broadwell (Gen8) compiler fixes to Monterey libigc.dylib:

        1. IGC::HalfPromotion::visitCallInst (0x1d40f0): replaces the broken
           Function::HasLLVMReservedName test (testb $0x20, 0x21(%rdi)), which
           prevented GenISA intrinsics ("llvm.genx.GenISA.*") from reaching
           handleGenIntrinsic, with Function::IntID != 0 (cmpl $0x0, 0x24(%rdi)).

        2. AIR::AirFunctionBuilder::CreateAirReadTexture / CreateAirWriteTexture:
           Monterey predates Metal 3.0 ushort (i16) texture coordinates and
           passes i16 coords/array/face/sample/lod directly into Gen8 sample ld
           and Typed Surface Read/Write messages (which have no 16-bit coord
           encoding on Gen8, causing invalid MsgLen payloads, uninitialized M8
           GRFs, and DC0/EU hangs in RenderBox/QuartzCore). Injects a Gen8-gated
           (eRenderCoreFamily <= 0xb) helper in the __TEXT padding cave at 0x2800
           that zero-extends scalar i16 and vector <N x i16> operands to i32.

        3. vISA::GlobalRA::expandSpillStackcall (0x4E65F0):
           Lowering live caller/callee-save spills across stack calls
           (visible_function_table / custom_fn in RenderBox/IconRendering) emits
           Gen9+ Split Send G4_sends (opcode 0x33) unconditionally without
           checking _getGenxPlatform(). Gen8 executes 0x33 as illegal/no-op,
           leaving stack-fill reads uninitialized and hanging PSD/EU units.
           Gated on _getGenxPlatform() < 2 in __TEXT cave 0x29A0, lowers
           stack-call saves to 1-GRF mov r127 + send r126 (mlen=2) via SR.
        """
        path = Path(source_files_path) / bundle_version / "System/Library/Extensions/AppleIntelGraphicsShared.bundle/Contents/MacOS/libigc.dylib"
        if not path.exists():
            logging.info(f"Error: Could not find {path}")
            raise Exception("Failed to find libigc.dylib, cannot patch!!!")

        data = bytearray(path.read_bytes())
        modified = False

        # 1. IGC::HalfPromotion::visitCallInst (0x1d40de..0x1d410c)
        hp_prefix = bytes.fromhex("488b7ee8807f1000755f4885ff745a4889f3")
        hp_suffix = bytes.fromhex("7416488b0380780801750d4c89f74889dee846000000eb3b")
        hp_orig = hp_prefix + bytes.fromhex("f6472120") + hp_suffix  # testb $0x20, 0x21(%rdi)
        hp_patched = hp_prefix + bytes.fromhex("837f2400") + hp_suffix  # cmpl $0x0, 0x24(%rdi)

        if hp_patched in data:
            logging.info("- libigc.dylib HalfPromotion patch already applied")
        else:
            match_count = data.count(hp_orig)
            if match_count != 1:
                raise Exception(f"Unexpected IGC HalfPromotion::visitCallInst signature count ({match_count}) in {path}")
            logging.info(f"- Patching {bundle_version} libigc.dylib IGC::HalfPromotion::visitCallInst for Broadwell")
            offset = data.find(hp_orig)
            data[offset:offset + len(hp_orig)] = hp_patched
            modified = True

        cave_patches = (
            (
                "Gen8 i16 texture coordinate",
                "AirFunctionBuilder",
                0x2800,
                bytes.fromhex(
                    "4889f04885f60f84a3000000488b4f20488b493083790c0b0f8f910000005548"
                    "89e5415641554154534883ec204c8b67284889f34c8b2e4d8b7424184c89f7e8"
                    "bcb5a1004939c50f850d0000004c89f7e8bbb5a100e92900000041807d08100f"
                    "853b000000493945180f85310000004c89f7e899b5a1004889c7418b7520e8cd"
                    "c7a10066c744241001014c89e74889de4889c24889e1e805f07600e903000000"
                    "4889d84883c4205b415c415d415e5dc3554889e54c89ff488b7548e840ffffff"
                    "488945484c89ff4889dee831ffffff4889c34c89ff488b7560e822ffffff4889"
                    "4560498d4760488945585dc30f1f4000554889e54c89ff4c89c6e801ffffff49"
                    "89c0498b7f28498b47605dc30f1f4000554889e54c89ff4889c6e8e1feffff48"
                    "89455848895d785dc30f1f8000000000554889e54c89ff488b7530e8c0feffff"
                    "488945304c89ff488b7550e8b0feffff488945504c89ff4889dee8a1feffff48"
                    "89c34c89ff488b7520e892feffff48894520498b4508488b78e85dc30f1f4000"
                    "554889e54c89ff4c89f6e871feffff4989c64d8b67280f2885a00000005dc3"
                ),
                (
                    (0xA1DE00, bytes.fromhex("554889e5b8b00600")),                      # Type::getInt16Ty
                    (0xA1DE10, bytes.fromhex("554889e5b8c80600")),                      # Type::getInt32Ty
                    (0xA1F050, bytes.fromhex("554889e54157415641554154534883ec184189f6")),  # VectorType::get
                    (0x7718A0, bytes.fromhex("554889e54157415641554154534883ec2848894dd0")),  # IRBuilder::CreateZExtOrTrunc
                ),
                (
                    (0x0A3C69, bytes.fromhex("498d47604889442448"),       bytes.fromhex("e842ecf5ff0f1f4000")),        # Read: coord/face/array
                    (0x0A3F96, bytes.fromhex("498b7f28498b4760"),         bytes.fromhex("e855e9f5ff0f1f00")),          # Read: ms sample
                    (0x0A4054, bytes.fromhex("488944244848895c2468"),     bytes.fromhex("e8b7e8f5ff0f1f440000")),      # Read: lod
                    (0x0A4B84, bytes.fromhex("498b4508488b78e8"),         bytes.fromhex("e8a7ddf5ff0f1f00")),          # Write: coord/face/array/sample
                    (0x0A5534, bytes.fromhex("4d8b67280f28842490000000"), bytes.fromhex("e847d4f5ff0f1f8000000000")),  # Write: lod
                ),
            ),
            (
                "Gen8 stack-call spill lowering",
                "GlobalRA::expandSpillStackcall",
                0x29A0,
                bytes.fromhex(
                    "e8db4b580083f8020f8c893d4e00c7042408000000e96a3d4e00909090909090"
                    "e8bb4b580083f8027c0d488b7c24384489fee9ba3f4e00488b7c24384489feba"
                    "0100000031c9e8858046004989c4498bbd28020000be0a000000418b542450b9"
                    "0a0000004531c041b9010000006a016a00e8daed3f004883c4104989c6498bbd"
                    "2802000031f6488b442450488b5010b9010000004531c041b90100000068ff00"
                    "00006a00e817ab50004883c410498bbd28020000be080000004889c2488b4c24"
                    "7041b8000100004531c9e831ff3f004889442420488b7c2418488b742440488d"
                    "542420e8b8f74100488b4424588b584881cb000100008b90b4000000488b88b8"
                    "0000004531d24531db4885c97407448b114c8b5908498bbd2802000031f64c8b"
                    "4424084c8b4c244841535241524156534154ba4a000000b908000000e8bf0d40"
                    "004883c4304589fde9f83b4e00"
                ),
                (
                    (0x587580, bytes.fromhex("554889e54883e4f8488d3de17b7e00ff")),                          # _getGenxPlatform
                    (0x46AA70, bytes.fromhex("554889e541574156534883e4f04883ec104189f7")),                  # GlobalRA::createMsgDesc
                    (0x4017F0, bytes.fromhex("554889e54157415641554154534883e4f04883ec3044894c241c4489")),  # IR_Builder::createSendMsgDesc
                    (0x50D560, bytes.fromhex("554889e54157415641554154534883e4f04883ec3044894c240c4489")),  # IR_Builder::createDstRegRegion
                    (0x4029A0, bytes.fromhex("554889e54883e4f04489c04989cb4989")),                          # IR_Builder::createMov
                    (0x422240, bytes.fromhex("554889e54157415641554154534883e4f04883ec104989d7")),          # list::insert
                    (0x4038A0, bytes.fromhex("554889e54157415641554154534883e4f04883ec104989fe")),          # IR_Builder::createInternalSendInst
                ),
                (
                    (0x4E671D, bytes.fromhex("c7042408000000"),   bytes.fromhex("e97ec2b1ff6690")),    # Cap chunk size <= 2 owords (1 GRF)
                    (0x4E6989, bytes.fromhex("488b7c24384489fe"), bytes.fromhex("e932c0b1ff0f1f00")),  # Emit mov r127 + send r126 (mlen=2)
                ),
            ),
        )

        for label, site_name, cave_offset, cave_bytes, target_checks, hooks in cave_patches:
            already_applied = (
                data[cave_offset:cave_offset + len(cave_bytes)] == cave_bytes
                and all(data[off:off + len(pat)] == pat for off, _, pat in hooks)
            )
            if already_applied:
                logging.info(f"- libigc.dylib {label} patch already applied")
                continue

            for off, expected in target_checks:
                if data[off:off + len(expected)] != expected:
                    raise Exception(f"Unexpected libigc.dylib target prologue at 0x{off:x} in {path}")
            if data[cave_offset:cave_offset + len(cave_bytes)] != bytes(len(cave_bytes)):
                raise Exception(f"Expected zeroed __TEXT cave at 0x{cave_offset:x} in {path}")
            for off, orig, _ in hooks:
                if data[off:off + len(orig)] != orig:
                    raise Exception(f"Unexpected {site_name} bytes at 0x{off:x} in {path}")

            logging.info(f"- Patching {bundle_version} libigc.dylib {label} for Broadwell")
            data[cave_offset:cave_offset + len(cave_bytes)] = cave_bytes
            for off, _, pat in hooks:
                data[off:off + len(pat)] = pat
            modified = True

        if modified:
            self._adhoc_resign_macho(data, "com.apple.libigc")
            path.write_bytes(data)
        return self._macho_is_adhoc_signed(data)


    def intel_igil_max_work_group_size_patch(
        self,
        source_files_path: Union[str, Path],
        bundle_version: str = "12.7.6",
    ) -> bool:
        """
        Ignore unsupported air.max_work_group_size metadata in legacy Intel
        libIGIL-Metal.dylib (Haswell 12.7.6 and Ivy Bridge 11.7.10).

        macOS's Metal 3802 compiler emits !{"air.max_work_group_size", ...} on
        compute kernels compiled with [[max_total_threads_per_threadgroup(N)]]
        (used by Chromium/Dawn WebGPU compute pipelines). In
        llvm::Processor_AIR_CL_1_0::processKernelFunction(llvm::MDNode*),
        libIGIL-Metal.dylib matches "air.max_work_group_size" and branches to
        a 14-byte stub that calls
        IGILErrorMessageHandlers::reportUnsupportedMaxWorkGroupSizeMetadataError
        before jumping back to the kernel-attribute loop continuation (eb e3).

        Replacing the 12-byte leaq + callq with NOPs lets the stub jump cleanly
        back to the loop continuation so air.max_work_group_size is ignored
        without falling into the unknown-metadata error path.
        """
        path = (
            Path(source_files_path)
            / bundle_version
            / "System/Library/Extensions/AppleIntelGraphicsShared.bundle/Contents/MacOS/libIGIL-Metal.dylib"
        )
        if not path.exists():
            logging.info(f"Error: Could not find {path}")
            raise Exception("Failed to find libIGIL-Metal.dylib, cannot patch!!!")

        suffix = bytes.fromhex("ebe3488d9d20feffff48c743f8000000004889dfe8")
        nop12 = bytes.fromhex("90" * 12)
        variants = (
            (
                "12.7.6",
                bytes.fromhex("4883c30849ffcf0f8512fcffffeb0e"),
                bytes.fromhex("488d3d115d0900e82d7af8ff"),
            ),
            (
                "11.7.10",
                bytes.fromhex("4883c30849ffcf0f8507fcffffeb0e"),
                bytes.fromhex("488d3d74b30900e83865f8ff"),
            ),
        )

        data = bytearray(path.read_bytes())

        for _, prefix, _ in variants:
            if prefix + nop12 + suffix in data:
                logging.info(f"- {bundle_version} libIGIL-Metal.dylib air.max_work_group_size patch already applied")
                return self._macho_is_adhoc_signed(data)

        matches = []
        for variant_label, prefix, call_bytes in variants:
            orig = prefix + call_bytes + suffix
            count = data.count(orig)
            if count > 0:
                matches.append((variant_label, orig, prefix + nop12 + suffix, count))

        if len(matches) != 1 or matches[0][3] != 1:
            total_matches = sum(m[3] for m in matches)
            raise Exception(
                f"Unexpected libIGIL-Metal.dylib air.max_work_group_size signature count ({total_matches}) in {path}"
            )

        _, orig, patched, _ = matches[0]
        logging.info(f"- Patching {bundle_version} libIGIL-Metal.dylib to ignore air.max_work_group_size metadata")
        offset = data.find(orig)
        data[offset:offset + len(orig)] = patched
        self._adhoc_resign_macho(data, "libIGIL-Metal")
        path.write_bytes(data)
        return self._macho_is_adhoc_signed(data)


    ANGLE_METAL_COMPAT_INSTALL_PATH = "/System/Library/PrivateFrameworks/libAngleMetalCompat.dylib"
    ANGLE_METAL_COMPAT_PSP_RELPATH = "AngleMetalCompat/System/Library/PrivateFrameworks/libAngleMetalCompat.dylib"
    ANGLE_MAC1_DRIVER_TARGETS = (
        (
            "Intel Ivy Bridge",
            "AppleIntelHD4000GraphicsMTLDriver.bundle",
            "AppleIntelHD4000GraphicsMTLDriver",
            "com.apple.driver.AppleIntelHD4000GraphicsMTLDriver",
        ),
        (
            "Intel Haswell",
            "AppleIntelHD5000GraphicsMTLDriver.bundle",
            "AppleIntelHD5000GraphicsMTLDriver",
            "com.apple.driver.AppleIntelHD5000GraphicsMTLDriver",
        ),
        (
            "Intel Broadwell",
            "AppleIntelBDWGraphicsMTLDriver.bundle",
            "AppleIntelBDWGraphicsMTLDriver",
            "com.apple.driver.AppleIntelBDWGraphicsMTLDriver",
        ),
        (
            "Nvidia Kepler",
            "GeForceMTLDriver.bundle",
            "GeForceMTLDriver",
            "com.apple.GeForceMTLDriver",
        ),
    )


    @staticmethod
    def _link_weak_dylib_macho(
        data: bytearray,
        dylib_path: str,
        current_version: int = 0x00000100,
        compat_version: int = 0x00000100,
    ) -> bool:
        """
        Append an 8-byte-aligned LC_LOAD_WEAK_DYLIB load command into existing
        Mach-O header slack without shifting segments, sections, or offsets.
        Returns True if modified, False if already linked weakly.
        """
        if len(data) < 32:
            raise Exception("Binary too small to be a 64-bit Mach-O")

        magic, cputype, _, _, ncmds, sizeofcmds, _, _ = struct.unpack_from("<IIIIIIII", data, 0)
        if magic != 0xFEEDFACF or cputype != 0x01000007:
            raise Exception(f"Unsupported Mach-O header (magic=0x{magic:x}, cputype=0x{cputype:x})")

        hdr_end = 32 + sizeofcmds
        if hdr_end > len(data):
            raise Exception("Mach-O load commands extend past EOF")

        dylib_bytes = dylib_path.encode("utf-8") + b"\x00"
        needed = (24 + len(dylib_bytes) + 7) & ~7

        dylib_cmds = {0xC, 0x80000018, 0x8000001F, 0x20, 0x80000023}
        linkedit_cmds = {0x1D, 0x26, 0x29, 0x80000033, 0x80000034}
        zerofill_types = {0x1, 0xC, 0x12}

        min_data_off = len(data)
        off = 32
        for _ in range(ncmds):
            if off + 8 > hdr_end:
                raise Exception("Truncated Mach-O load command")
            cmd, cmdsize = struct.unpack_from("<II", data, off)
            if cmdsize < 8 or (cmdsize % 8) != 0 or off + cmdsize > hdr_end:
                raise Exception(f"Invalid Mach-O load command size {cmdsize} at 0x{off:x}")

            if cmd == 0x19:  # LC_SEGMENT_64
                if cmdsize < 72:
                    raise Exception("Truncated LC_SEGMENT_64")
                _, _, fileoff, filesize, _, _, nsects, _ = struct.unpack_from("<QQQQIIII", data, off + 24)
                if 72 + nsects * 80 > cmdsize:
                    raise Exception("LC_SEGMENT_64 sections exceed cmdsize")
                if filesize > 0 and fileoff > 0 and fileoff < min_data_off:
                    min_data_off = fileoff
                for s in range(nsects):
                    s_off = off + 72 + s * 80
                    _, sect_size, sect_offset, _, _, _, sect_flags = struct.unpack_from("<QQIIIII", data, s_off + 32)
                    if sect_size > 0 and sect_offset > 0 and (sect_flags & 0xFF) not in zerofill_types:
                        if sect_offset < min_data_off:
                            min_data_off = sect_offset
            elif cmd == 0x2:  # LC_SYMTAB
                if cmdsize >= 24:
                    symoff, nsyms, stroff, strsize = struct.unpack_from("<IIII", data, off + 8)
                    if nsyms > 0 and 0 < symoff < min_data_off:
                        min_data_off = symoff
                    if strsize > 0 and 0 < stroff < min_data_off:
                        min_data_off = stroff
            elif cmd == 0xB:  # LC_DYSYMTAB
                if cmdsize >= 80:
                    vals = struct.unpack_from("<18I", data, off + 8)
                    for count_idx, off_idx in ((7, 6), (9, 8), (11, 10), (13, 12), (15, 14), (17, 16)):
                        if vals[count_idx] > 0 and 0 < vals[off_idx] < min_data_off:
                            min_data_off = vals[off_idx]
            elif cmd in (0x22, 0x80000022):  # LC_DYLD_INFO / LC_DYLD_INFO_ONLY
                if cmdsize >= 48:
                    vals = struct.unpack_from("<10I", data, off + 8)
                    for idx in range(0, 10, 2):
                        if vals[idx + 1] > 0 and 0 < vals[idx] < min_data_off:
                            min_data_off = vals[idx]
            elif cmd in linkedit_cmds:
                if cmdsize >= 16:
                    dataoff, datasize = struct.unpack_from("<II", data, off + 8)
                    if datasize > 0 and 0 < dataoff < min_data_off:
                        min_data_off = dataoff
            elif cmd in dylib_cmds:
                if cmdsize < 24:
                    raise Exception("Truncated dylib load command")
                name_off = struct.unpack_from("<I", data, off + 8)[0]
                if name_off < 24 or name_off >= cmdsize:
                    raise Exception("Invalid dylib name offset")
                raw = bytes(data[off + name_off:off + cmdsize])
                nul = raw.find(b"\x00")
                if nul == -1:
                    raise Exception("Unterminated dylib name")
                existing = raw[:nul].decode("utf-8", errors="replace")
                if existing == dylib_path:
                    if cmd == 0x80000018:
                        return False
                    raise Exception(f"Dylib {dylib_path} already linked with non-weak command 0x{cmd:x}")

            off += cmdsize

        if off != hdr_end:
            raise Exception("Mach-O load command walk mismatch")

        slack = min_data_off - hdr_end if min_data_off > hdr_end else 0
        if slack < needed:
            raise Exception(f"Insufficient Mach-O header slack ({slack}B < {needed}B)")

        cmd_blob = bytearray(needed)
        struct.pack_into("<IIIIII", cmd_blob, 0, 0x80000018, needed, 24, 2, current_version, compat_version)
        cmd_blob[24:24 + len(dylib_bytes)] = dylib_bytes
        data[hdr_end:hdr_end + needed] = cmd_blob

        struct.pack_into("<II", data, 16, ncmds + 1, sizeofcmds + needed)
        return True


    def angle_metal_compat_link_driver(
        self,
        driver_binary_path: Union[str, Path],
        identifier: str,
        dylib_path: str = ANGLE_METAL_COMPAT_INSTALL_PATH,
        bundle_root: Optional[Path] = None,
    ) -> bool:
        path = Path(driver_binary_path)
        if not path.exists():
            logging.info(f"Error: Could not find {path}")
            raise Exception(f"Failed to find {path.name}, cannot link ANGLE Metal compatibility library!!!")

        data = bytearray(path.read_bytes())
        if not self._link_weak_dylib_macho(data, dylib_path):
            logging.info(f"- {path.name} already weakly linked to {Path(dylib_path).name}")
            return False

        logging.info(f"- Linking {path.name} -> {dylib_path} (LC_LOAD_WEAK_DYLIB)")
        self._adhoc_resign_macho(data, identifier, bundle_root=bundle_root)
        path.write_bytes(data)
        return True


    def angle_metal_compat_link_drivers(
        self,
        source_files_path: Union[str, Path],
        driver_versions: dict[str, str],
        dylib_path: str = ANGLE_METAL_COMPAT_INSTALL_PATH,
    ) -> list[Path]:
        """
        Weakly link staged MTLGPUFamilyMac1 Metal driver binaries in source_files_path
        against libAngleMetalCompat.dylib and rebuild their embedded ad-hoc code
        signatures in place.
        """
        root = Path(source_files_path)
        linked: list[Path] = []
        for _, bundle_name, exec_name, identifier in self.ANGLE_MAC1_DRIVER_TARGETS:
            bundle_version = driver_versions.get(bundle_name)
            if not bundle_version:
                continue
            bundle_dir = root / bundle_version / "System/Library/Extensions" / bundle_name
            primary = bundle_dir / "Contents/MacOS" / exec_name
            if self.angle_metal_compat_link_driver(primary, identifier, dylib_path=dylib_path, bundle_root=bundle_dir):
                linked.append(primary)
        return linked


    def angle_metal_compat_has_adhoc_drivers(
        self,
        source_files_path: Union[str, Path],
        driver_versions: dict[str, str],
    ) -> bool:
        """
        Return True if any staged MTLGPUFamilyMac1 driver targeted for
        libAngleMetalCompat.dylib linking carries an ad-hoc code signature.
        """
        root = Path(source_files_path)
        for _, bundle_name, exec_name, _ in self.ANGLE_MAC1_DRIVER_TARGETS:
            bundle_version = driver_versions.get(bundle_name)
            if not bundle_version:
                continue
            primary = root / bundle_version / "System/Library/Extensions" / bundle_name / "Contents/MacOS" / exec_name
            if primary.is_file() and self._macho_is_adhoc_signed(primary):
                return True
        return False


    def install_angle_metal_compat_dylib(
        self,
        mount_location: Union[str, Path],
        source_files_path: Optional[Union[str, Path]] = None,
    ) -> bool:
        """
        Install compiled libAngleMetalCompat.dylib to the target root volume's
        /System/Library/PrivateFrameworks directory (sandbox-allowed by system.sb).
        Prefers the staged PatcherSupportPkg copy (signed under PatchCraft Root CA)
        and falls back to the bundled payload copy when absent.
        Returns True if the installed dylib carries an ad-hoc signature.
        """
        src: Optional[Path] = None
        if source_files_path is not None:
            staged = Path(source_files_path) / self.ANGLE_METAL_COMPAT_PSP_RELPATH
            if staged.is_file():
                src = staged
        if src is None:
            src = Path(self.constants.angle_metal_compat_dylib_path)
        if not src.is_file():
            raise Exception(f"Missing ANGLE Metal compatibility library payload at {src}")

        mount_root = Path(mount_location) if str(mount_location) not in ("", "/") else Path("/")
        dest_dir = mount_root / "System/Library/PrivateFrameworks"
        dest = dest_dir / src.name
        logging.info(f"- Installing {src.name} to {dest_dir}")
        subprocess_wrapper.run_as_root_and_verify(
            ["/usr/bin/ditto", str(src), str(dest)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        subprocess_wrapper.run_as_root_and_verify(
            ["/bin/chmod", "755", str(dest)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        subprocess_wrapper.run_as_root_and_verify(
            ["/usr/sbin/chown", "root:wheel", str(dest)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        return self._macho_is_adhoc_signed(src)


    def amd_gcn_tahoe_compat_patch(
        self,
        source_files_path: Union[str, Path],
        bundle_version: str = "12.7.6-GCN-Extended-25",
    ) -> bool:
        """
        Update GCN31001Compat.dylib inside 12.7.6-GCN-Extended-25
        AMDMTLBronzeDriver.bundle so MTLTextureDescriptorInternal.descriptorPrivate
        and MTLRenderPassDescriptorInternal._metal31001BronzeDescriptorPrivate
        translate Tahoe's shifted private descriptor layouts for Monterey Bronze.

        If the staged PatcherSupportPkg bundle already ships the updated shim
        (e.g. a newer Dortania-signed PatcherSupportPkg release), leave the
        bundle untouched so its original CA signature remains intact.

        Returns True when the resulting bundle contains ad-hoc signed Mach-O
        binaries (requiring amfi=0x80), or False when CA-signed.
        """
        bundle_dir = (
            Path(source_files_path)
            / bundle_version
            / "System/Library/Extensions/AMDMTLBronzeDriver.bundle"
        )
        bronze_path = bundle_dir / "Contents/MacOS/AMDMTLBronzeDriver"
        compat_path = bundle_dir / "Contents/MacOS/GCN31001Compat.dylib"
        if not bronze_path.is_file() or not compat_path.is_file():
            logging.info(f"Error: Could not find {compat_path}")
            raise Exception("Failed to find AMDMTLBronzeDriver GCN31001Compat.dylib, cannot patch!!!")

        existing_compat = compat_path.read_bytes()
        if (
            b"MTLTextureDescriptorInternal" in existing_compat
            and b"MTLRenderPassDescriptorInternal" in existing_compat
        ):
            logging.info(f"- {bundle_version} GCN31001Compat.dylib already includes Tahoe texture/render-pass descriptor fixes")
            return self._macho_is_adhoc_signed(existing_compat) or self._macho_is_adhoc_signed(bronze_path)

        src_compat = Path(self.constants.gcn31001_compat_dylib_path)
        if not src_compat.is_file():
            raise Exception(f"Missing GCN31001Compat.dylib payload at {src_compat}")

        new_compat = src_compat.read_bytes()
        cd_info = self._macho_code_directory_info(new_compat)
        if cd_info is None:
            raise Exception(f"Invalid Mach-O code signature in {src_compat}")
        _, new_cdhash = cd_info

        logging.info(f"- Updating {bundle_version} GCN31001Compat.dylib for Tahoe texture/render-pass descriptor ABI")
        compat_path.write_bytes(new_compat)
        os.chmod(compat_path, 0o755)

        code_resources_path = bundle_dir / "Contents/_CodeSignature/CodeResources"
        if code_resources_path.is_file():
            cr_data = plistlib.loads(code_resources_path.read_bytes())
            files2 = cr_data.get("files2")
            if isinstance(files2, dict) and "MacOS/GCN31001Compat.dylib" in files2:
                files2["MacOS/GCN31001Compat.dylib"] = {
                    "cdhash": new_cdhash,
                    "requirement": f'cdhash H"{new_cdhash.hex()}"',
                }
                code_resources_path.write_bytes(plistlib.dumps(cr_data, fmt=plistlib.FMT_XML))

        bronze_data = bytearray(bronze_path.read_bytes())
        self._adhoc_resign_macho(bronze_data, "com.apple.AMDMTLBronzeDriver", bundle_root=bundle_dir)
        bronze_path.write_bytes(bronze_data)
        return self._macho_is_adhoc_signed(new_compat) or self._macho_is_adhoc_signed(bronze_data)


    def amd_tahoe_selector_patch(
        self,
        source_files_path: Union[str, Path],
        patch_vega: bool = True,
        patch_navi: bool = True,
    ) -> bool:
        """
        Restore Monterey 12.5 IOConnectCallMethod selectors in 12.5-25 AMD Vega and Navi
        userspace drivers so they match 12.5-23.4 AMDRadeonX5000/X6000.kext (where
        ForceLegacyMode remains at 0x102, getIOSurfaceInfo is 0x103, and
        RsrcAndXorByteFlag is 0x106).
        """
        sel_0x102 = bytes.fromhex("be02010000")
        sel_0x103 = bytes.fromhex("be03010000")
        sel_0x105 = bytes.fromhex("be05010000")
        sel_0x106 = bytes.fromhex("be06010000")

        targets = (
            (
                patch_vega,
                "12.5-25/System/Library/Extensions/AMDRadeonX5000MTLDriver.bundle/Contents/MacOS/AMDRadeonX5000MTLDriver",
                "com.apple.AMDRadeonX5000MTLDriver",
                (
                    (
                        "GFX9AMD_MtlTexture::initIOSurfaceWithDevice",
                        bytes.fromhex("459048894424100f57c00f11042489df"),
                        sel_0x102,
                        sel_0x103,
                        bytes.fromhex("b9010000004531c04531c9e893f526"),
                    ),
                    (
                        "amdMtl_HWL_CompressionMgr_AcquireCondFlag",
                        bytes.fromhex("100f57c00f11042441b90c00000089c7"),
                        sel_0x105,
                        sel_0x106,
                        bytes.fromhex("31d231c9e884de2c00498b45006641"),
                    ),
                ),
            ),
            (
                patch_vega,
                "12.5-25/System/Library/Extensions/AMDRadeonX5000GLDriver.bundle/Contents/MacOS/AMDRadeonX5000GLDriver",
                "com.apple.AMDRadeonX5000GLDriver",
                (
                    (
                        "_glrAMD_GFX9_LoadSysTextureIOSurface",
                        bytes.fromhex("24184c896424100f57c00f11042489c7"),
                        sel_0x102,
                        sel_0x103,
                        bytes.fromhex("4c89eab9010000004531c04531c9e8"),
                    ),
                ),
            ),
            (
                patch_navi,
                "12.5-25/System/Library/Extensions/AMDRadeonX6000MTLDriver.bundle/Contents/MacOS/AMDRadeonX6000MTLDriver",
                "com.apple.AMDRadeonX6000MTLDriver",
                (
                    (
                        "GFXAAMD_MtlTexture::initIOSurfaceWithDevice",
                        bytes.fromhex("459048894424100f57c00f11042489df"),
                        sel_0x102,
                        sel_0x103,
                        bytes.fromhex("b9010000004531c04531c9e86d8926"),
                    ),
                    (
                        "amdMtl_HWL_CompressionMgr_AcquireCondFlag",
                        bytes.fromhex("100f57c00f11042441b90c00000089c7"),
                        sel_0x105,
                        sel_0x106,
                        bytes.fromhex("31d231c9e8ac743a00498b45006641"),
                    ),
                ),
            ),
            (
                patch_navi,
                "12.5-25/System/Library/Extensions/AMDRadeonX6000GLDriver.bundle/Contents/MacOS/AMDRadeonX6000GLDriver",
                "com.apple.AMDRadeonX6000GLDriver",
                (
                    (
                        "_glrAMD_GFX10_LoadSysTextureIOSurface",
                        bytes.fromhex("24184c896424100f57c00f11042489c7"),
                        sel_0x102,
                        sel_0x103,
                        bytes.fromhex("4c89eab9010000004531c04531c9e8"),
                    ),
                ),
            ),
        )

        root = Path(source_files_path)
        any_adhoc = False
        for enabled, rel_path, identifier, sites in targets:
            if not enabled:
                continue
            path = root / rel_path
            if not path.exists():
                logging.info(f"Error: Could not find {path}")
                raise Exception(f"Failed to find {path.name}, cannot patch!!!")

            data = bytearray(path.read_bytes())
            modified = False
            for site_name, prefix, broken, fixed, suffix in sites:
                orig = prefix + broken + suffix
                patched = prefix + fixed + suffix
                if patched in data:
                    logging.info(f"- {path.name} {site_name} selector patch already applied")
                else:
                    match_count = data.count(orig)
                    if match_count != 1:
                        raise Exception(f"Unexpected {site_name} signature count ({match_count}) in {path}")
                    logging.info(f"- Patching {path.name} {site_name} selector for 12.5-23.4 kext compatibility")
                    offset = data.find(orig)
                    data[offset:offset + len(orig)] = patched
                    modified = True

            if modified:
                self._adhoc_resign_macho(data, identifier, bundle_root=path.parents[2])
                path.write_bytes(data)
            if self._macho_is_adhoc_signed(data):
                any_adhoc = True
        return any_adhoc


    def amd_vega_iosurface_patch(self, source_files_path: Union[str, Path]) -> None:
        """
        Fix the missed Monterey IOSurface::getPixelFormat() offset (0xa4 -> 0x80)
        in 12.5-23.4 AMDRadeonX5000.kext AMDRadeonX5000_AMDGFX9Resource::initIOSurfacePlane
        for macOS 14.4+ IOSurface layout compatibility.
        """
        path = Path(source_files_path) / "12.5-23.4/System/Library/Extensions/AMDRadeonX5000.kext/Contents/MacOS/AMDRadeonX5000"
        if not path.exists():
            logging.info(f"Error: Could not find {path}")
            raise Exception(f"Failed to find {path.name}, cannot patch!!!")

        data = bytearray(path.read_bytes())
        prefix = bytes.fromhex("0000027522498b86e0000000488b4010")
        suffix = bytes.fromhex("750b498186c8000000000400005b415e")
        orig = prefix + bytes.fromhex("81b8a400000076303234") + suffix
        patched = prefix + bytes.fromhex("81b88000000076303234") + suffix

        if patched in data:
            logging.info("- AMDRadeonX5000 initIOSurfacePlane IOSurface offset patch already applied")
            return

        match_count = data.count(orig)
        if match_count != 1:
            raise Exception(f"Unexpected AMDRadeonX5000 initIOSurfacePlane signature count ({match_count}) in {path}")

        logging.info("- Patching 12.5-23.4 AMDRadeonX5000 initIOSurfacePlane IOSurface offset for 14.4+ compatibility")
        offset = data.find(orig)
        data[offset:offset + len(orig)] = patched
        self._adhoc_resign_macho(data, "com.apple.kext.AMDRadeonX5000", bundle_root=path.parents[2])
        path.write_bytes(data)


    def generate_patchset_plist(
        self,
        patchset: dict,
        file_name: str,
        kdk_used: Path,
        metallib_used: Path,
        output_dir: Optional[Union[str, Path]] = None,
        detected_os: Optional[int] = None,
        detected_os_minor: Optional[int] = None,
        detected_os_build: Optional[str] = None,
        custom_signature_intact: bool = True,
    ):
        """
        Generate patchset file for user reference

        Parameters:
            patchset (dict): Dictionary of patchset, sys_patch/patchsets
            file_name (str): Name of the file to write to
            kdk_used (Path): Path to the KDK used, if any

        Returns:
            bool: True if successful, False if not

        """

        if output_dir is not None:
            source_dir = Path(output_dir)
            source_dir.mkdir(parents=True, exist_ok=True)
        else:
            payload_dir = Path(self.constants.payload_path)
            if payload_dir.is_dir() and os.access(payload_dir, os.W_OK):
                source_dir = payload_dir
            else:
                source_dir = Path(tempfile.mkdtemp(prefix="ocpbp_plist_"))

        source_path_file = source_dir / file_name

        target_os = detected_os if detected_os is not None else self.constants.detected_os
        target_minor = detected_os_minor if detected_os_minor is not None else self.constants.detected_os_minor
        target_build = detected_os_build if detected_os_build is not None else self.constants.detected_os_build

        kdk_string = "Not applicable"
        if kdk_used:
            kdk_string = kdk_used

        metallib_used_string = "Not applicable"
        if metallib_used:
            metallib_used_string = metallib_used

        data = {
            "OpenCore Legacy Patcher": f"v{self.constants.patcher_version}",
            "PatcherSupportPkg": f"v{self.constants.patcher_support_pkg_version}",
            "PatcherSupportPkgSource": self.constants.url_patcher_support_pkg,
            "Time Patched": f"{datetime.now().strftime('%B %d, %Y @ %H:%M:%S')}",
            "Commit URL": f"{self.constants.commit_info[2]}",
            "Kernel Debug Kit Used": f"{kdk_string}",
            "Metal Library Used": f"{metallib_used_string}",
            "OS Version": f"{target_os}.{target_minor} ({target_build})",
            "Custom Signature": bool(custom_signature_intact and Path(self.constants.payload_local_binaries_root_path / ".signed").exists()),
        }

        data.update(patchset)

        if source_path_file.exists():
            os.remove(source_path_file)

        with source_path_file.open("wb") as f:
            plistlib.dump(data, f, sort_keys=False)

        self.last_generated_plist_path = source_path_file

        if source_path_file.exists():
            return True

        return False


    def unlock_window_server_caching(
        self,
        target_data_mount: Optional[Union[str, Path]] = None,
    ) -> None:
        """
        Clear legacy uchg write locks placed on WindowServer cache/temp directories
        by earlier OCLP builds before migrating to targeted AMD shader cache clearing.
        """
        data_root = (
            Path(target_data_mount)
            if (target_data_mount and str(target_data_mount) not in ("", "/"))
            else Path("/")
        )
        var_folders = data_root / "private/var/folders"
        if not var_folders.is_dir():
            return

        subprocess_wrapper.run_as_root(
            [
                "/usr/bin/find",
                "-P",
                str(var_folders),
                "-mindepth", "4",
                "-maxdepth", "4",
                "-type", "d",
                "(",
                "-path", f"{var_folders}/*/*/C/WindowServer",
                "-o", "-path", f"{var_folders}/*/*/T/WindowServer",
                ")",
                "-exec", "/usr/bin/chflags", "nouchg", "{}", "+",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )


    def clear_amd_shader_caches(
        self,
        drivers: set[str],
        target_data_mount: Optional[Union[str, Path]] = None,
    ) -> None:
        """
        Clear preexisting AMD shader caches

        The newer shaders on disk do not work with Monterey's shader format
        and will crash the MTLDriver, delete them so that we can generate
        them for the Monterey drivers
        """
        groups = {
            "AMDMTLBronzeDriver.bundle":      "400[0-5]",
            "AMDRadeonX5000MTLDriver.bundle": "500[0-2]",
            "AMDRadeonX6000MTLDriver.bundle": "600[0-5]",
        }
        architectures = "|".join(group for driver, group in groups.items() if driver in drivers)
        if not architectures:
            return

        data_root = (
            Path(target_data_mount)
            if (target_data_mount and str(target_data_mount) not in ("", "/"))
            else Path("/")
        )
        var_folders = data_root / "private/var/folders"
        if not var_folders.is_dir():
            return

        logging.info("Clearing AMD Metal shader caches")
        result = subprocess_wrapper.run_as_root([
            "/usr/bin/find", "-P", "-E", str(var_folders),
            "-maxdepth", "9", "-type", "f",
            "-regex", f".*/C/([^/]+/)*com[.]apple[.]metal/16777236_({architectures})/functions[0-9]*[.](data|list)",
            "-delete",
        ], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if result.returncode != 0:
            logging.warning("Could not clear all AMD shader caches")
            subprocess_wrapper.log(result)


    def clear_graphics_caches(
        self,
        target_data_mount: Optional[Union[str, Path]] = None,
    ) -> None:
        """
        Purge stale Metal shader and icon caches on the Data volume after patching
        Broadwell libigc.dylib or Metal 3802 drivers/shims.

        Legacy MTLDriver UUIDs and Metal compiler caches on the Data volume are not
        invalidated by APFS snapshot reversion or user-space shim updates alone.
        """
        data_root = (
            Path(target_data_mount)
            if (target_data_mount and str(target_data_mount) not in ("", "/"))
            else Path("/")
        )
        logging.info("- Clearing Metal shader and icon caches")

        var_folders = data_root / "private/var/folders"
        if var_folders.is_dir():
            subprocess_wrapper.run_as_root(
                [
                    "/usr/bin/find",
                    str(var_folders),
                    "-mindepth", "4",
                    "-maxdepth", "6",
                    "-path", f"{var_folders}/*/*/C/*",
                    "(",
                    "-name", "com.apple.metal",
                    "-o", "-name", "com.apple.metalfe",
                    "-o", "-name", "com.apple.WindowServer",
                    "-o", "-name", "com.apple.dock.iconcache",
                    "-o", "-name", "com.apple.iconservices",
                    "-o", "-name", "com.apple.iconservicesagent",
                    ")",
                    "-prune",
                    "-exec", "/bin/rm", "-rf", "{}", "+",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )

        iconservices_store = data_root / "Library/Caches/com.apple.iconservices.store"
        if iconservices_store.exists():
            subprocess_wrapper.run_as_root(
                ["/bin/rm", "-rf", str(iconservices_store)],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )

    clear_broadwell_graphics_caches = clear_graphics_caches


    def install_rsr_repair_binary(
        self,
        mount_location: Optional[Union[str, Path]] = None,
        detected_os: Optional[int] = None,
    ):
        """
        Installs RSRRepair

        RSRRepair is a utility that will sync the SysKC and BootKC in the event of a panic

        With macOS 13.2, Apple implemented the Rapid Security Response System
        However Apple added a half baked snapshot reversion system if seal was broken,
        which forgets to handle Preboot BootKC syncing.

        Thus this application will try to re-sync the BootKC with SysKC in the event of a panic
            Reference: https://github.com/dortania/OpenCore-Legacy-Patcher/issues/1019

        This is a (hopefully) temporary work-around, however likely to stay.
        RSRRepair has the added bonus of fixing desynced KCs from 'bless', so useful in Big Sur+
            Source: https://github.com/flagersgit/RSRRepair

        """

        target_os = detected_os if detected_os is not None else self.constants.detected_os
        if target_os < os_data.os_data.big_sur:
            return

        logging.info("Installing Kernel Collection syncing utility")
        if mount_location and str(mount_location) not in ("", "/"):
            mount_base = Path(mount_location)
            src = Path(self.constants.rsrrepair_userspace_path)
            if not src.exists():
                logging.info(f"- Failed to find RSRRepair binary at {src}")
                return

            target_etc = (mount_base / "private/etc") if (mount_base / "private/etc").is_dir() else (mount_base / "etc")
            if not target_etc.exists():
                subprocess_wrapper.run_as_root(["/bin/mkdir", "-p", str(target_etc)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

            dest = target_etc / "rc.server"
            result = subprocess_wrapper.run_as_root(["/usr/bin/ditto", str(src), str(dest)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            if result.returncode != 0:
                logging.info("- Failed to install RSRRepair to target root")
                subprocess_wrapper.log(result)
                return
            subprocess_wrapper.run_as_root(["/bin/chmod", "755", str(dest)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            subprocess_wrapper.run_as_root(["/usr/sbin/chown", "root:wheel", str(dest)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            return

        result = subprocess_wrapper.run_as_root([self.constants.rsrrepair_userspace_path, "--install"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if result.returncode != 0:
            logging.info("- Failed to install RSRRepair")
            subprocess_wrapper.log(result)