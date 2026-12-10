"""
Encryption utilities for Roblox Account Manager
Handles hardware-based and password-based encryption
"""

import os
import json
import base64
import binascii
import hashlib
import platform
import subprocess
from Crypto.Cipher import AES  # nosec B413
from Crypto.Random import get_random_bytes  # nosec B413  (re-exported)
from Crypto.Protocol.KDF import PBKDF2, scrypt  # nosec B413

from utils.atomic_file import write_json_atomic

_MACHINE_ID_CACHE = {}

# Password key derivation. "pbkdf2" (100k rounds) is what older builds wrote; new and upgraded
# data uses scrypt, which costs an attacker memory as well as time for every guess.
KDF_PBKDF2 = "pbkdf2"
KDF_SCRYPT = "scrypt"
_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2 ** 17, 8, 1

# The Windows-protected vault: a random data key, sealed by Windows (DPAPI, this user only)
# and, for when Windows can't open it (new Windows install, profile reset), by a recovery code.
VAULT_SCHEME = "dpapi-v2"
_DPAPI_ENTROPY = b"NIGHT MANAGER vault v2"
_RECOVERY_AAD = b"NIGHT MANAGER recovery v1"
_RECOVERY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"    # no 0/O, 1/I

class EncryptionError(Exception):
    pass

class EncryptedDataError(EncryptionError):
    pass

class HardwareDecryptionError(EncryptionError):
    pass

class PasswordDecryptionError(EncryptionError):
    pass

class VaultKeyError(EncryptionError):
    """Windows could not open the vault key (and no working recovery code was given)."""
    pass


def scrypt_key(secret: bytes, salt: bytes) -> bytes:
    return scrypt(secret, salt, 32, N=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P)


def dpapi_protect(data: bytes) -> bytes:
    import win32crypt
    # CRYPTPROTECT_UI_FORBIDDEN: never show a prompt.
    return win32crypt.CryptProtectData(data, "NIGHT MANAGER vault", _DPAPI_ENTROPY, None, None, 0x1)


def dpapi_unprotect(blob: bytes) -> bytes:
    import win32crypt
    return win32crypt.CryptUnprotectData(blob, _DPAPI_ENTROPY, None, None, 0x1)[1]


def new_recovery_code() -> str:
    """25 characters from a 32-letter alphabet (125 bits), shown as 5 groups of 5."""
    raw = "".join(_RECOVERY_ALPHABET[b % 32] for b in get_random_bytes(25))
    return "-".join(raw[i:i + 5] for i in range(0, 25, 5))


def normalize_recovery_code(code: str) -> str:
    text = "".join(ch for ch in str(code or "").upper() if ch.isalnum())
    return text


def seal_with_recovery_code(data_key: bytes, code: str) -> dict:
    salt = get_random_bytes(16)
    cipher = AES.new(scrypt_key(normalize_recovery_code(code).encode("ascii"), salt), AES.MODE_GCM)
    cipher.update(_RECOVERY_AAD)
    sealed, tag = cipher.encrypt_and_digest(data_key)
    b64 = lambda raw: base64.b64encode(raw).decode("ascii")
    return {"kdf": KDF_SCRYPT, "salt": b64(salt), "nonce": b64(cipher.nonce), "tag": b64(tag), "key": b64(sealed)}


def open_with_recovery_code(sealed: dict, code: str) -> bytes:
    try:
        raw = {k: base64.b64decode(sealed[k], validate=True) for k in ("salt", "nonce", "tag", "key")}
        cipher = AES.new(
            scrypt_key(normalize_recovery_code(code).encode("ascii"), raw["salt"]), AES.MODE_GCM,
            nonce=raw["nonce"],
        )
        cipher.update(_RECOVERY_AAD)
        return cipher.decrypt_and_verify(raw["key"], raw["tag"])
    except Exception as exc:
        raise VaultKeyError("The recovery code did not open the vault key.") from exc

def _decode_encrypted_package(encrypted_package):
    if not isinstance(encrypted_package, dict):
        raise EncryptedDataError("The encrypted payload is not an object.")

    required = ("nonce", "tag", "ciphertext")
    if any(not isinstance(encrypted_package.get(key), str) for key in required):
        raise EncryptedDataError("The encrypted payload is missing required fields.")

    try:
        return tuple(
            base64.b64decode(encrypted_package[key], validate=True)
            for key in required
        )
    except (ValueError, TypeError, binascii.Error) as exc:
        raise EncryptedDataError(
            "The encrypted payload contains invalid encoded data."
        ) from exc

class HardwareEncryption:
    """This-PC encryption. With a vault data key (the Windows-protected vault) everything is
    written with that key; data from older builds, sealed with a key derived from machine
    identifiers, is still read."""

    def __init__(self, data_key: bytes | None = None):
        self.data_key = data_key
        self._machine_id = None
        self._key = None

    # The machine-identifier key is only worked out when something needs it.
    @property
    def machine_id(self):
        if self._machine_id is None:
            self._machine_id = self._get_machine_id()
        return self._machine_id

    @machine_id.setter
    def machine_id(self, value):
        self._machine_id = value

    @property
    def key(self):
        if self._key is None:
            self._key = self._derive_key_from_machine_id(self.machine_id)
        return self._key

    @key.setter
    def key(self, value):
        self._key = value
    
    def _get_machine_id(self):
        """Generate unique machine ID from hardware identifiers"""
        cached = _MACHINE_ID_CACHE.get("stable")
        if cached:
            return cached
        machine_id = self._get_machine_id_wmi() or self._get_machine_id_per_query()
        _MACHINE_ID_CACHE["stable"] = machine_id
        return machine_id

    def _get_machine_id_wmi(self):
        # The same three values _get_machine_id_per_query reads, queried in-process
        # through WMI: ~0.15s instead of ~1.9s for three PowerShell starts. Lines are
        # joined like PowerShell prints them, so the ID (and the key) is identical.
        if platform.system() != "Windows":
            return None
        try:
            import pythoncom
            import win32com.client
            pythoncom.CoInitialize()
        except Exception:
            return None
        def _read_identifiers():
            # Every COM object lives in this scope and is released before CoUninitialize.
            service = win32com.client.GetObject(r"winmgmts:root\cimv2")
            identifiers = []
            for wmi_class, prop in (
                ("Win32_ComputerSystemProduct", "UUID"),
                ("Win32_Processor", "ProcessorId"),
                ("Win32_BaseBoard", "SerialNumber"),
            ):
                values = [
                    getattr(item, prop)
                    for item in service.ExecQuery(f"SELECT {prop} FROM {wmi_class}")
                ]
                identifiers.append(
                    "\r\n".join("" if v is None else str(v) for v in values).strip()
                )
            return identifiers

        try:
            machine_string = "-".join(_read_identifiers())
            return hashlib.sha256(machine_string.encode()).hexdigest()
        except Exception:
            return None
        finally:
            pythoncom.CoUninitialize()

    def _get_machine_id_per_query(self):
        cached = _MACHINE_ID_CACHE.get("per_query")
        if cached:
            return cached
        identifiers = []

        try:
            if platform.system() == "Windows":
                CREATE_NO_WINDOW = 0x08000000

                def _ps(command):
                    output = subprocess.check_output(
                        [
                            "powershell",
                            "-NoProfile",
                            "-NonInteractive",
                            "-Command",
                            command,
                        ],
                        creationflags=CREATE_NO_WINDOW,
                        stderr=subprocess.DEVNULL,
                        timeout=10,
                    )
                    return output.decode(errors="ignore").strip()

                identifiers.append(
                    _ps("(Get-CimInstance Win32_ComputerSystemProduct).UUID")
                )
                identifiers.append(
                    _ps("(Get-CimInstance Win32_Processor).ProcessorId")
                )
                identifiers.append(
                    _ps("(Get-CimInstance Win32_BaseBoard).SerialNumber")
                )
            else:
                identifiers.append(platform.node())
                identifiers.append(str(os.getuid()) if hasattr(os, 'getuid') else "0")
        except Exception:
            identifiers.append(platform.node())
            identifiers.append(platform.machine())

        machine_string = "-".join(identifiers)
        machine_id = hashlib.sha256(machine_string.encode()).hexdigest()
        _MACHINE_ID_CACHE["per_query"] = machine_id
        return machine_id

    def _get_v264_machine_id(self):
        cached = _MACHINE_ID_CACHE.get("v264")
        if cached:
            return cached

        identifiers = []
        try:
            if platform.system() == "Windows":
                CREATE_NO_WINDOW = 0x08000000
                command = (
                    "$computer=Get-CimInstance Win32_ComputerSystemProduct;"
                    "$processor=Get-CimInstance Win32_Processor;"
                    "$board=Get-CimInstance Win32_BaseBoard;"
                    "Write-Output $computer.UUID;"
                    "Write-Output $processor.ProcessorId;"
                    "Write-Output $board.SerialNumber"
                )
                output = subprocess.check_output(
                    [
                        "powershell",
                        "-NoProfile",
                        "-NonInteractive",
                        "-Command",
                        command,
                    ],
                    creationflags=CREATE_NO_WINDOW,
                    stderr=subprocess.DEVNULL,
                    timeout=15,
                )
                identifiers.extend(
                    line.strip()
                    for line in output.decode(errors="ignore").splitlines()
                    if line.strip()
                )
            else:
                identifiers.append(platform.node())
                identifiers.append(str(os.getuid()) if hasattr(os, 'getuid') else "0")
        except Exception:
            identifiers.append(platform.node())
            identifiers.append(platform.machine())

        machine_string = "-".join(identifiers)
        machine_id = hashlib.sha256(machine_string.encode()).hexdigest()
        _MACHINE_ID_CACHE["v264"] = machine_id
        return machine_id

    def _get_legacy_machine_id(self):
        cached = _MACHINE_ID_CACHE.get("legacy")
        if cached:
            return cached
        identifiers = [platform.node(), platform.machine()]
        machine_string = "-".join(identifiers)
        machine_id = hashlib.sha256(machine_string.encode()).hexdigest()
        _MACHINE_ID_CACHE["legacy"] = machine_id
        return machine_id
    
    def _derive_key_from_machine_id(self, machine_id):
        """Derive encryption key from machine ID"""
        salt = b'roblox_account_manager_salt_v1'
        key = PBKDF2(machine_id, salt, dkLen=32, count=100000)
        return key
    
    def encrypt_data(self, data):
        """Encrypt data using hardware-based key"""
        if isinstance(data, dict):
            data = json.dumps(data, indent=2, ensure_ascii=False)
        
        data_bytes = data.encode('utf-8')
        
        cipher = AES.new(self.data_key or self.key, AES.MODE_GCM)
        nonce = cipher.nonce
        
        ciphertext, tag = cipher.encrypt_and_digest(data_bytes)
        
        encrypted_package = {
            'nonce': base64.b64encode(nonce).decode('utf-8'),
            'tag': base64.b64encode(tag).decode('utf-8'),
            'ciphertext': base64.b64encode(ciphertext).decode('utf-8')
        }
        if self.data_key:
            encrypted_package['scheme'] = VAULT_SCHEME
        
        return encrypted_package
    
    def decrypt_data(self, encrypted_package):
        """Decrypt data using hardware-based key"""
        nonce, tag, ciphertext = _decode_encrypted_package(encrypted_package)
        if encrypted_package.get('scheme') == VAULT_SCHEME:
            if not self.data_key:
                raise HardwareDecryptionError("This data needs the vault key, which is not open.")
            try:
                cipher = AES.new(self.data_key, AES.MODE_GCM, nonce=nonce)
                data_string = cipher.decrypt_and_verify(ciphertext, tag).decode('utf-8')
            except Exception as exc:
                raise HardwareDecryptionError("The vault key did not authenticate the data.") from exc
            try:
                return json.loads(data_string)
            except Exception:
                return data_string

        def _decrypt_with_key(key):
            cipher = AES.new(key, AES.MODE_GCM, nonce=nonce)
            data_bytes = cipher.decrypt_and_verify(ciphertext, tag)
            data_string = data_bytes.decode('utf-8')
            try:
                return json.loads(data_string)
            except Exception:
                return data_string

        try:
            result = _decrypt_with_key(self.key)
            return result
        except Exception:
            pass

        candidate_ids = {self.machine_id}
        for source, machine_id_getter in (
            ("per_query", self._get_machine_id_per_query),
            ("v264", self._get_v264_machine_id),
            ("legacy", self._get_legacy_machine_id),
        ):
            machine_id = machine_id_getter()
            if machine_id in candidate_ids:
                continue
            candidate_ids.add(machine_id)
            try:
                key = self._derive_key_from_machine_id(machine_id)
                result = _decrypt_with_key(key)
                if source == "per_query":
                    # The one-call read disagreed with the original method here;
                    # keep using the original so saved data stays readable.
                    self.machine_id, self.key = machine_id, key
                    _MACHINE_ID_CACHE["stable"] = machine_id
                    source = "stable"
                return result
            except Exception:
                pass

        raise HardwareDecryptionError(
            "The hardware-encrypted data could not be authenticated with a compatible key."
        )


class PasswordEncryption:
    """Password-based encryption for portable account data"""
    
    def __init__(self, password, salt=None, kdf=KDF_PBKDF2):
        if salt is None:
            self.salt = get_random_bytes(32)
        else:
            if isinstance(salt, str):
                self.salt = base64.b64decode(salt)
            else:
                self.salt = salt
        if kdf not in (KDF_PBKDF2, KDF_SCRYPT):
            raise ValueError(f"Unknown key derivation: {kdf}")
        self.kdf = kdf

        self.key = self._derive_key_from_password(password)
        self._legacy_key = self.key
        if kdf == KDF_SCRYPT:
            self._legacy_key = None
        elif isinstance(password, str):
            try:
                legacy_bytes = password.encode('latin-1')
            except UnicodeEncodeError:
                self._legacy_key = None
            else:
                if legacy_bytes != password.encode('utf-8'):
                    self._legacy_key = PBKDF2(legacy_bytes, self.salt, dkLen=32, count=100000)
    
    def _derive_key_from_password(self, password):
        # Pass explicit bytes so Unicode passwords do not use the library's Latin-1 default.
        password_bytes = password.encode('utf-8') if isinstance(password, str) else password
        if self.kdf == KDF_SCRYPT:
            return scrypt_key(password_bytes, self.salt)
        key = PBKDF2(password_bytes, self.salt, dkLen=32, count=100000)
        return key
    
    def get_salt_b64(self):
        """Get base64-encoded salt"""
        return base64.b64encode(self.salt).decode('utf-8')
    
    def encrypt_data(self, data):
        """Encrypt data using password-based key"""
        if isinstance(data, dict):
            data = json.dumps(data, indent=2, ensure_ascii=False)
        
        data_bytes = data.encode('utf-8')
        
        cipher = AES.new(self.key, AES.MODE_GCM)
        nonce = cipher.nonce
        
        ciphertext, tag = cipher.encrypt_and_digest(data_bytes)
        
        encrypted_package = {
            'password_encoding': 'utf-8',
            'kdf': self.kdf,
            'nonce': base64.b64encode(nonce).decode('utf-8'),
            'tag': base64.b64encode(tag).decode('utf-8'),
            'ciphertext': base64.b64encode(ciphertext).decode('utf-8')
        }
        
        return encrypted_package
    
    def decrypt_data(self, encrypted_package):
        """Decrypt data using password-based key"""
        nonce, tag, ciphertext = _decode_encrypted_package(encrypted_package)
        try:
            encoding = encrypted_package.get('password_encoding')
            if encoding not in (None, 'utf-8'):
                raise ValueError('Unsupported password encoding')
            if encrypted_package.get('kdf', KDF_PBKDF2) != self.kdf:
                raise ValueError('The data was sealed with another key derivation')
            key = self.key if encoding == 'utf-8' else self._legacy_key
            if key is None:
                raise ValueError('Password cannot unlock legacy data')
            cipher = AES.new(key, AES.MODE_GCM, nonce=nonce)
            data_bytes = cipher.decrypt_and_verify(ciphertext, tag)
            data_string = data_bytes.decode('utf-8')
            try:
                return json.loads(data_string)
            except Exception:
                return data_string
        except Exception as e:
            raise PasswordDecryptionError(
                "The password did not authenticate the encrypted data."
            ) from e


class EncryptionConfig:
    """Manages encryption configuration and settings"""
    
    def __init__(self, config_file="encryption_config.json"):
        self.config_file = config_file
        self.config = self._load_config()
        if self.config.pop('password_hash', None) is not None:
            # Older builds stored an unsalted SHA-256 of the password here. Nothing
            # reads it (AES-GCM already checks the password), and it let anyone with
            # this file test guesses far faster than the PBKDF2 key allows.
            try:
                self.save_config()
            except Exception as e:
                print(f"[WARNING] Could not remove the stored password hash: {e}")

    def _load_config(self):
        """Load encryption configuration from file"""
        if os.path.exists(self.config_file):
            try:
                with open(self.config_file, 'r', encoding='utf-8') as f:
                    loaded = json.load(f)
                return loaded if isinstance(loaded, dict) else {}
            except:
                return {}
        return {}

    def save_config(self):
        """Save encryption configuration to file"""
        write_json_atomic(self.config_file, self.config)
    
    def is_encryption_enabled(self):
        """Check if encryption is enabled"""
        return self.config.get('encryption_enabled', False)
    
    def is_setup_complete(self):
        """Check if encryption setup has been completed"""
        if self.config.get('setup_completed', False):
            return True
        if 'encryption_method' in self.config or 'encryption_enabled' in self.config:
            return True
        return False
    
    def get_encryption_method(self):
        """Get current encryption method"""
        return self.config.get('encryption_method', None)
    
    def get_salt(self):
        """Get stored salt for password encryption"""
        return self.config.get('salt', None)

    def get_kdf(self):
        return self.config.get('kdf', KDF_PBKDF2)

    def get_vault(self):
        """The Windows-protected vault's sealed keys ({"dpapi": b64, "recovery": {...}}), or None."""
        vault = self.config.get('vault')
        return vault if isinstance(vault, dict) and vault.get('dpapi') else None
    
    def enable_hardware_encryption(self):
        """Enable hardware-based encryption"""
        self.config['encryption_enabled'] = True
        self.config['encryption_method'] = 'hardware'
        self.config['setup_completed'] = True
        self.save_config()
    
    def enable_password_encryption(self, salt, kdf=KDF_SCRYPT):
        """Enable password-based encryption"""
        self.config['encryption_enabled'] = True
        self.config['encryption_method'] = 'password'
        self.config['salt'] = salt
        self.config['kdf'] = kdf
        self.config.pop('vault', None)
        self.config['setup_completed'] = True
        self.save_config()

    def enable_vault(self, dpapi_b64: str, recovery: dict):
        self.config['encryption_enabled'] = True
        self.config['encryption_method'] = 'hardware'
        self.config['vault'] = {'dpapi': dpapi_b64, 'recovery': recovery}
        self.config['setup_completed'] = True
        self.save_config()
    
    def disable_encryption(self):
        """Disable encryption"""
        self.config['encryption_enabled'] = False
        self.config['encryption_method'] = None
        self.config['setup_completed'] = True
        if 'salt' in self.config:
            del self.config['salt']
        self.save_config()
    
    def reset_encryption(self):
        """Reset encryption settings completely"""
        self.config.clear()
        self.save_config()
    
    def set_encryption_method(self, method):
        """Set encryption method without data"""
        if method == 'hardware':
            self.enable_hardware_encryption()
        elif method == 'password':
            pass
        else:
            raise ValueError(f"Invalid encryption method: {method}")
