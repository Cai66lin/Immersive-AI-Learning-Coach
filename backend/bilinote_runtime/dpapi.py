"""Windows当前用户DPAPI；只处理密文，不提供明文查看接口。"""

import ctypes
import os


class CredentialError(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


class WindowsProtector:
    available = os.name == 'nt'

    def _convert(self, value, decrypt=False):
        if not self.available:
            raise CredentialError('credential_unavailable')
        from ctypes import wintypes

        class Blob(ctypes.Structure):
            _fields_ = [('size', wintypes.DWORD), ('data', ctypes.POINTER(ctypes.c_ubyte))]

        try:
            crypt = ctypes.WinDLL('crypt32.dll', use_last_error=True, winmode=0x800)
            kernel = ctypes.WinDLL('kernel32.dll', use_last_error=True, winmode=0x800)
            function = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
            function.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                                 ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
            function.restype = wintypes.BOOL
            kernel.LocalFree.argtypes = [ctypes.c_void_p]
            kernel.LocalFree.restype = ctypes.c_void_p
            buffer = ctypes.create_string_buffer(value, len(value))
            source = Blob(len(value), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
            output = Blob()
            # UI_FORBIDDEN；不设置全机共享标志，沿用原用户绑定方式。
            if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(output)):
                raise CredentialError('credential_unreadable' if decrypt else 'credential_save_failed')
            try:
                if not 0 < output.size <= 1048576:
                    raise CredentialError('credential_unreadable')
                return ctypes.string_at(output.data, output.size)
            finally:
                kernel.LocalFree(output.data)
        except CredentialError:
            raise
        except Exception:
            raise CredentialError('credential_unreadable' if decrypt else 'credential_save_failed') from None

    def protect(self, value):
        return self._convert(value)

    def unprotect(self, value):
        return self._convert(value, True)
