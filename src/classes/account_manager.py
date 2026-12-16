"""
Account Manager class
Handles account storage, browser automation, and account management
"""

import os
import json
import time
import tempfile
import shutil
import traceback
import threading
import base64
import requests

from .encryption import (
    KDF_PBKDF2,
    KDF_SCRYPT,
    EncryptedDataError,
    EncryptionConfig,
    HardwareDecryptionError,
    HardwareEncryption,
    PasswordDecryptionError,
    PasswordEncryption,
    VaultKeyError,
    dpapi_protect,
    dpapi_unprotect,
    get_random_bytes,
    new_recovery_code,
    open_with_recovery_code,
    seal_with_recovery_code,
)
from .operation_result import OperationResult, unexpected_result
from .roblox_api import RobloxAPI, set_cookie_rotation_sink
from utils.app_paths import get_data_dir
from utils.atomic_file import write_json_atomic

class AccountManagerStartupError(Exception):
    pass

class PasswordRequiredError(AccountManagerStartupError):
    pass

class AccountPasswordError(AccountManagerStartupError):
    pass

class HardwareAccountDecryptionError(AccountManagerStartupError):
    pass

class VaultLockedError(AccountManagerStartupError):
    """Windows could not open the vault key: the recovery code is needed."""

class AccountDataError(AccountManagerStartupError):
    pass

_ACCOUNTS_FILE_NAME = "saved_accounts.json"
_ENCRYPTION_CONFIG_NAME = "encryption_config.json"
_SWITCH_BACKUP_DIR = ".encryption_switch_backup"
_SWITCH_BACKUP_COMPLETE = "complete"
_STALE_LOGIN_PROFILE_SECONDS = 3600


def recover_interrupted_encryption_switch(data_folder=None):
    """Put back the account file and its encryption config if a method switch died halfway.

    The two files are rewritten one after the other. A crash between them would leave
    accounts encrypted with a key the config no longer describes, so the switch copies
    both first and only deletes the copies once both writes are done.
    """
    data_folder = data_folder or get_data_dir()
    backup_dir = os.path.join(data_folder, _SWITCH_BACKUP_DIR)
    if not os.path.isdir(backup_dir):
        return False
    restored = False
    if os.path.exists(os.path.join(backup_dir, _SWITCH_BACKUP_COMPLETE)):
        for name in (_ACCOUNTS_FILE_NAME, _ENCRYPTION_CONFIG_NAME):
            backup = os.path.join(backup_dir, name)
            target = os.path.join(data_folder, name)
            if os.path.exists(backup):
                os.replace(backup, target)
            elif os.path.exists(target):
                # The file did not exist before the switch started.
                os.remove(target)
        restored = True
        print("[WARNING] An interrupted encryption switch was rolled back.")
    shutil.rmtree(backup_dir, ignore_errors=True)
    return restored


def cleanup_stale_login_profiles():
    # Browser login profiles hold a signed-in .ROBLOSECURITY cookie. A crash during
    # login leaves them in %TEMP%, so remove any that outlived the 5 minute login window.
    temp_root = tempfile.gettempdir()
    cutoff = time.time() - _STALE_LOGIN_PROFILE_SECONDS
    try:
        names = os.listdir(temp_root)
    except OSError:
        return
    for name in names:
        if not name.startswith("roblox_login_"):
            continue
        path = os.path.join(temp_root, name)
        try:
            if os.path.isdir(path) and os.path.getmtime(path) < cutoff:
                shutil.rmtree(path, ignore_errors=True)
        except OSError:
            pass


class RobloxAccountManager:

    def __init__(self, password=None, recovery_code=None):
        self.data_folder = get_data_dir()
        if not os.path.exists(self.data_folder):
            os.makedirs(self.data_folder)
        recover_interrupted_encryption_switch(self.data_folder)

        self.accounts_file = os.path.join(self.data_folder, _ACCOUNTS_FILE_NAME)
        self.encryption_config = EncryptionConfig(os.path.join(self.data_folder, _ENCRYPTION_CONFIG_NAME))
        self.encryptor = None
        self.secure_settings = {}
        self._secure_settings_encryptor = None
        self._unavailable_secure_settings = None
        self._accounts_lock = threading.RLock()
        self._browser_setup_lock = threading.Lock()
        self._pre_launch_hook = None
        # One launch of an account at a time: a second click waits, then sees the first.
        self._launch_locks: dict[str, threading.Lock] = {}
        self._launch_locks_guard = threading.Lock()

        if self.encryption_config.is_encryption_enabled():
            method = self.encryption_config.get_encryption_method()
            if method == 'hardware':
                vault = self.encryption_config.get_vault()
                data_key = self._open_vault(vault, recovery_code) if vault else None
                self.encryptor = HardwareEncryption(data_key)
            elif method == 'password':
                if password is None:
                    raise PasswordRequiredError(
                        "Password is required for password-based encryption."
                    )
                salt = self.encryption_config.get_salt()
                if not salt:
                    raise AccountDataError(
                        "Password encryption is enabled, but its salt is missing."
                    )
                try:
                    self.encryptor = PasswordEncryption(
                        password, salt, kdf=self.encryption_config.get_kdf(),
                    )
                except Exception as exc:
                    raise AccountDataError(
                        "The password encryption configuration is invalid."
                    ) from exc
        
        self.accounts = self.load_accounts()
        self.temp_profile_dir = None
        set_cookie_rotation_sink(self._on_cookie_rotated)
        self._after_unlock(password)

    # The vault

    def _open_vault(self, vault, recovery_code=None):
        """The vault's data key: from Windows, or from the recovery code (then sealed again
        for this Windows user once the accounts have opened)."""
        try:
            return dpapi_unprotect(base64.b64decode(vault['dpapi'], validate=True))
        except Exception as exc:
            if not recovery_code:
                raise VaultLockedError(
                    "Windows could not open the vault key on this account."
                ) from exc
        try:
            key = open_with_recovery_code(vault.get('recovery') or {}, recovery_code)
        except VaultKeyError as exc:
            raise VaultLockedError("The recovery code did not open the vault.") from exc
        self._reseal_vault_key = key
        return key

    def _after_unlock(self, password):
        """Housekeeping once the accounts are open; never stops the app from starting."""
        key = getattr(self, '_reseal_vault_key', None)
        if key:
            self._reseal_vault_key = None
            try:
                vault = dict(self.encryption_config.get_vault() or {})
                vault['dpapi'] = base64.b64encode(dpapi_protect(key)).decode('ascii')
                self.encryption_config.config['vault'] = vault
                self.encryption_config.save_config()
                print("[SUCCESS] The vault opened with the recovery code and is sealed for this Windows account again")
            except Exception as exc:
                print(f"[WARNING] Could not seal the vault key for this Windows account: {exc}")
        if (
            password is not None
            and self.encryption_config.get_encryption_method() == 'password'
            and self.encryption_config.get_kdf() == KDF_PBKDF2
        ):
            try:
                self.upgrade_password_kdf(password)
            except Exception as exc:
                print(f"[WARNING] Password protection upgrade skipped: {type(exc).__name__}: {exc}")

    def vault_enabled(self) -> bool:
        return (
            self.encryption_config.get_encryption_method() == 'hardware'
            and self.encryption_config.get_vault() is not None
        )

    def upgrade_password_kdf(self, password):
        """Re-seals password-encrypted accounts with scrypt (same password, new salt)."""
        def _apply():
            encryptor = PasswordEncryption(password, None, kdf=KDF_SCRYPT)
            self.encryption_config.enable_password_encryption(encryptor.get_salt_b64(), KDF_SCRYPT)
            self.encryptor = encryptor
        self._rekey('password-kdf', _apply)
        print("[SUCCESS] Password protection upgraded to scrypt")

    def upgrade_to_vault(self) -> str:
        """Moves This-PC encryption to the Windows-protected vault. Returns the recovery code,
        which is shown once and never stored."""
        if self.get_encryption_method() != 'hardware':
            raise ValueError("The vault replaces This-PC encryption; switch to it first.")
        if self.vault_enabled():
            raise ValueError("The vault is already on.")
        key = get_random_bytes(32)
        sealed = dpapi_protect(key)
        if dpapi_unprotect(sealed) != key:
            raise VaultKeyError("Windows did not give the vault key back unchanged.")
        code = new_recovery_code()
        recovery = seal_with_recovery_code(key, code)
        if open_with_recovery_code(recovery, code) != key:
            raise VaultKeyError("The recovery code did not open the vault key it sealed.")

        def _apply():
            self.encryption_config.enable_vault(base64.b64encode(sealed).decode('ascii'), recovery)
            self.encryptor = HardwareEncryption(key)
        self._rekey('vault', _apply)
        print("[SUCCESS] Accounts moved to the Windows-protected vault")
        return code

    def new_vault_recovery_code(self) -> str:
        """A new recovery code for the vault (the old one stops working)."""
        if not self.vault_enabled() or not getattr(self.encryptor, 'data_key', None):
            raise ValueError("The vault is not on.")
        key = self.encryptor.data_key
        code = new_recovery_code()
        recovery = seal_with_recovery_code(key, code)
        if open_with_recovery_code(recovery, code) != key:
            raise VaultKeyError("The new recovery code did not open the vault key.")
        with self._accounts_lock:
            vault = dict(self.encryption_config.get_vault())
            vault['recovery'] = recovery
            self.encryption_config.config['vault'] = vault
            self.encryption_config.save_config()
        return code

    def _verify_saved(self):
        """Reads the account file back and checks it opens to the same accounts."""
        with open(self.accounts_file, 'r', encoding='utf-8') as f:
            data = json.load(f)
        if data.get('encrypted'):
            if not self.encryptor:
                raise AccountDataError("The rewritten account file is encrypted, but no key is set.")
            data = self.encryptor.decrypt_data(data.get('data'))
        accounts = data.get('accounts') if isinstance(data, dict) and isinstance(data.get('accounts'), dict) else data
        if not isinstance(accounts, dict) or set(accounts) != set(self.accounts):
            raise AccountDataError("The rewritten account file does not hold the same accounts.")

    def _rekey(self, label, apply):
        """Rewrites the account file under a new key or method, with both files copied first:
        anything failing (or the process dying) puts the old files back."""
        with self._accounts_lock:
            backup_dir = os.path.join(self.data_folder, _SWITCH_BACKUP_DIR)
            shutil.rmtree(backup_dir, ignore_errors=True)
            os.makedirs(backup_dir)
            for name in (_ACCOUNTS_FILE_NAME, _ENCRYPTION_CONFIG_NAME):
                source = os.path.join(self.data_folder, name)
                if os.path.exists(source):
                    shutil.copy2(source, os.path.join(backup_dir, name))
            with open(os.path.join(backup_dir, _SWITCH_BACKUP_COMPLETE), 'w', encoding='utf-8') as f:
                f.write(label)

            old_config = dict(self.encryption_config.config)
            old_encryptor = self.encryptor
            try:
                apply()
                self._save_accounts_unlocked()
                self._verify_saved()
            except BaseException:
                self.encryptor = old_encryptor
                self.encryption_config.config = old_config
                try:
                    recover_interrupted_encryption_switch(self.data_folder)
                except Exception as exc:
                    print(f"[ERROR] Could not roll back the encryption change: {exc}")
                raise
            shutil.rmtree(backup_dir, ignore_errors=True)

    def _on_cookie_rotated(self, old_cookie, new_cookie):
        # Roblox replaced an account's .ROBLOSECURITY: save the new one before the old one
        # stops working, or the account would read as expired months from now.
        with self._accounts_lock:
            for username, data in self.accounts.items():
                if isinstance(data, dict) and data.get('cookie') == old_cookie:
                    data['cookie'] = new_cookie
                    self.save_accounts()
                    print(f"[INFO] Roblox refreshed {username}'s sign-in; the new cookie is saved")
                    return

    def set_pre_launch_hook(self, callback) -> None:
        # Set the callback that runs before Roblox launches.
        self._pre_launch_hook = callback
        
    def load_accounts(self):
        """Load saved accounts from JSON file"""
        if os.path.exists(self.accounts_file):
            try:
                with open(self.accounts_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
            except json.JSONDecodeError as exc:
                raise AccountDataError(
                    "saved_accounts.json does not contain valid JSON."
                ) from exc
            except OSError as exc:
                raise AccountDataError(
                    "saved_accounts.json could not be read."
                ) from exc

            if not isinstance(data, dict):
                raise AccountDataError(
                    "saved_accounts.json does not contain an account object."
                )

            if data.get('encrypted'):
                if not self.encryptor:
                    raise AccountDataError(
                        "The account file is encrypted, but encryption is disabled in its configuration."
                    )
                try:
                    decrypted_data = self.encryptor.decrypt_data(data.get('data'))
                except PasswordDecryptionError as exc:
                    raise AccountPasswordError(
                        "The password did not authenticate saved_accounts.json."
                    ) from exc
                except HardwareDecryptionError as exc:
                    raise HardwareAccountDecryptionError(
                        "The hardware-encrypted account file could not be opened with a compatible key."
                    ) from exc
                except EncryptedDataError as exc:
                    raise AccountDataError(
                        "saved_accounts.json contains a malformed encrypted payload."
                    ) from exc

                accounts = self._extract_accounts_payload(decrypted_data)
                self._migrate_accounts(accounts)
                return accounts

            accounts = self._extract_accounts_payload(data)
            self._migrate_accounts(accounts)
            return accounts
        self.secure_settings = {}
        return {}

    def _extract_accounts_payload(self, data):
        """Support legacy account-only files and wrapped account+secure-settings files."""
        if not isinstance(data, dict):
            raise AccountDataError(
                "The decrypted account payload is not an object."
            )

        if isinstance(data.get('accounts'), dict):
            secure = data.get('secure_settings', {})
            self.secure_settings = self._deserialize_secure_settings(secure)
            accounts = data.get('accounts', {})
            if not isinstance(accounts, dict):
                raise AccountDataError(
                    "The decrypted accounts field is not an object."
                )
            return accounts

        self.secure_settings = {}
        self._unavailable_secure_settings = None
        return data

    def _get_secure_settings_encryptor(self):
        # Keep support for secure settings written by older no-encryption builds.
        if self._secure_settings_encryptor is None:
            self._secure_settings_encryptor = HardwareEncryption()
        return self._secure_settings_encryptor

    def _serialize_secure_settings(self):
        if self._unavailable_secure_settings is not None:
            return dict(self._unavailable_secure_settings)
        return dict(self.secure_settings)

    def _deserialize_secure_settings(self, secure):
        if not isinstance(secure, dict):
            self._unavailable_secure_settings = None
            return {}
        if not secure.get('encrypted'):
            self._unavailable_secure_settings = None
            return dict(secure)
        if (
            secure.get('method') != 'hardware'
            or secure.get('version') != 1
            or not isinstance(secure.get('data'), dict)
        ):
            self._unavailable_secure_settings = dict(secure)
            print("[ERROR] Secure settings use an unsupported encrypted format")
            return {}
        try:
            decrypted = self._get_secure_settings_encryptor().decrypt_data(secure['data'])
            if isinstance(decrypted, dict):
                self._unavailable_secure_settings = None
                return decrypted
            print("[ERROR] Decrypted secure settings are not valid")
        except Exception as e:
            print(f"[ERROR] Failed to decrypt secure settings: {type(e).__name__}")
        self._unavailable_secure_settings = dict(secure)
        return {}
    
    def _migrate_accounts(self, accounts):
        """Migrate old account data to include new fields"""
        for username, account_data in accounts.items():
            if isinstance(account_data, dict):
                if 'note' not in account_data:
                    account_data['note'] = ''
                if 'cookie_valid' not in account_data:
                    account_data['cookie_valid'] = None
    
    def save_accounts(self):
        """Save accounts to JSON file"""
        with self._accounts_lock:
            self._save_accounts_unlocked()

    def _save_accounts_unlocked(self):
        payload = {
            'accounts': self.accounts,
            'secure_settings': self._serialize_secure_settings(),
        }
        if self.encryptor:
            payload = {
                'encrypted': True,
                'data': self.encryptor.encrypt_data(payload),
            }
        write_json_atomic(self.accounts_file, payload)

    def get_secure_setting(self, key, default=""):
        """Read a sensitive setting stored alongside encrypted account data."""
        with self._accounts_lock:
            return self.secure_settings.get(key, default)

    def set_secure_setting(self, key, value):
        setting_key = str(key or "").strip()
        if not setting_key:
            return OperationResult.failure(
                "SECURE_SETTING_KEY_INVALID",
                "Secure Setting Could Not Be Saved",
                "The secure setting name is invalid.",
            )
        if self._unavailable_secure_settings is not None:
            return OperationResult.failure(
                "SECURE_SETTINGS_UNAVAILABLE",
                "Secure Setting Could Not Be Saved",
                "Encrypted secure settings could not be opened on this computer.",
                detail="The existing encrypted secure settings were preserved.",
            )
        had_previous = setting_key in self.secure_settings
        previous = self.secure_settings.get(setting_key)
        try:
            with self._accounts_lock:
                self.secure_settings[setting_key] = value
                self.save_accounts()
            return OperationResult.success()
        except Exception as e:
            with self._accounts_lock:
                if had_previous:
                    self.secure_settings[setting_key] = previous
                else:
                    self.secure_settings.pop(setting_key, None)
            print(
                f"[ERROR] Failed to save secure setting '{setting_key}': "
                f"{type(e).__name__}: {e}"
            )
            return unexpected_result(
                f"Saving secure setting '{setting_key}'",
                e,
            )

    def remove_secure_setting(self, key):
        setting_key = str(key or "").strip()
        if not setting_key:
            return OperationResult.failure(
                "SECURE_SETTING_KEY_INVALID",
                "Secure Setting Could Not Be Removed",
                "The secure setting name is invalid.",
            )
        if self._unavailable_secure_settings is not None:
            return OperationResult.failure(
                "SECURE_SETTINGS_UNAVAILABLE",
                "Secure Setting Could Not Be Removed",
                "Encrypted secure settings could not be opened on this computer.",
                detail="The existing encrypted secure settings were preserved.",
            )
        had_previous = setting_key in self.secure_settings
        previous = self.secure_settings.get(setting_key)
        try:
            with self._accounts_lock:
                self.secure_settings.pop(setting_key, None)
                self.save_accounts()
            return OperationResult.success()
        except Exception as e:
            with self._accounts_lock:
                if had_previous:
                    self.secure_settings[setting_key] = previous
            print(
                f"[ERROR] Failed to remove secure setting '{setting_key}': "
                f"{type(e).__name__}: {e}"
            )
            return unexpected_result(
                f"Removing secure setting '{setting_key}'",
                e,
            )

    def create_temp_profile(self):
        # Create a temporary browser profile directory.
        self.temp_profile_dir = tempfile.mkdtemp(prefix="roblox_login_")
        return self.temp_profile_dir
    
    def cleanup_temp_profile(self, profile_dir=None):
        # Clean one temporary browser profile without touching active profiles.
        target_dir = profile_dir or self.temp_profile_dir
        if target_dir and os.path.exists(target_dir):
            try:
                shutil.rmtree(target_dir)
            except:
                pass
    
    @staticmethod
    def _browser_value(browser, key, default=""):
        if isinstance(browser, dict):
            return browser.get(key, default)
        return getattr(browser, key, default)

    @staticmethod
    def _chromium_major_version(executable_path):
        # Chromium-based browsers install into a folder named after their version
        # beside the executable, for example "157.1.99.57" for Chromium 157.
        try:
            majors = [
                int(name.split(".")[0])
                for name in os.listdir(os.path.dirname(executable_path))
                if name.split(".")[0].isdigit() and name.count(".") == 3
            ]
        except (OSError, ValueError):
            return ""
        return str(max(majors)) if majors else ""

    def setup_browser_driver(self, browser=None, browser_path=None):
        if browser is None:
            selected_key = "chromium" if browser_path and "chromium" in browser_path.lower() else "chrome"
            bundled_driver = (
                os.path.join(os.path.dirname(browser_path), "chromedriver.exe")
                if selected_key == "chromium" and browser_path
                else ""
            )
            browser = {
                "key": selected_key,
                "label": "Chromium" if selected_key == "chromium" else "Google Chrome",
                "driver_type": "chrome",
                "executable_path": browser_path or "",
                "driver_path": bundled_driver,
                "bundled": selected_key == "chromium",
            }

        browser_key = str(self._browser_value(browser, "key", "chrome")).lower()
        browser_label = self._browser_value(browser, "label", browser_key)
        executable_path = self._browser_value(browser, "executable_path", "")
        driver_path = self._browser_value(browser, "driver_path", "")
        bundled = bool(self._browser_value(browser, "bundled", False))
        profile_dir = self.create_temp_profile()

        from selenium import webdriver
        from selenium.common.exceptions import SessionNotCreatedException
        from selenium.common.exceptions import WebDriverException

        if executable_path and not os.path.isfile(executable_path):
            self.cleanup_temp_profile(profile_dir)
            return OperationResult.failure(
                f"{browser_key.upper()}_NOT_INSTALLED",
                f"{browser_label} Not Found",
                (
                    f"{browser_label} could not be found. Select another browser or "
                    "use the built-in Chromium under Settings -> Misc."
                ),
                detail=f"Expected path: {executable_path}",
            )

        try:
            if browser_key == "firefox":
                from selenium.webdriver.firefox.options import Options

                options = Options()
                if executable_path:
                    options.binary_location = executable_path
                options.add_argument("-profile")
                options.add_argument(profile_dir)
                options.set_preference("dom.webdriver.enabled", False)
                options.set_preference("useAutomationExtension", False)
            elif browser_key in ("chrome", "chromium", "brave"):
                from selenium.webdriver.chrome.options import Options

                options = Options()
                if executable_path:
                    options.binary_location = executable_path
                options.add_argument(f"--user-data-dir={profile_dir}")
                options.add_argument("--no-first-run")
                options.add_argument("--no-default-browser-check")
                options.add_argument("--disable-blink-features=AutomationControlled")
                options.add_experimental_option("excludeSwitches", ["enable-automation", "enable-logging"])
                options.add_experimental_option("useAutomationExtension", False)
                options.add_argument("--log-level=3")
                options.add_argument("--silent")
                options.add_argument("--disable-logging")
                options.add_argument("--disable-gpu-logging")
                options.add_argument("--disable-default-apps")
                options.add_argument("--disable-extensions")
                options.add_argument("--disable-plugins")
                options.add_argument("--disable-dev-shm-usage")
                options.add_argument("--no-sandbox")
                options.add_argument("--disable-gpu")
                options.add_argument("--disable-background-timer-throttling")
                options.add_argument("--disable-renderer-backgrounding")
                options.add_argument("--disable-backgrounding-occluded-windows")
                options.add_argument("--disable-component-extensions-with-background-pages")
                options.add_argument("--disable-hang-monitor")
                options.add_argument("--disable-prompt-on-repost")
                options.add_argument("--disable-domain-reliability")
                options.add_argument("--disable-component-update")
                options.add_argument("--disable-background-networking")
                options.add_argument("--aggressive-cache-discard")
                if browser_key == "brave":
                    # Selenium Manager matches ChromeDriver to a Chrome version,
                    # so pass Brave's Chromium major version explicitly.
                    brave_major = self._chromium_major_version(executable_path)
                    if brave_major:
                        options.browser_version = brave_major
            elif browser_key == "edge":
                from selenium.webdriver.edge.options import Options

                options = Options()
                if executable_path:
                    options.binary_location = executable_path
                options.add_argument(f"--user-data-dir={profile_dir}")
                options.add_argument("--no-first-run")
                options.add_argument("--no-default-browser-check")
                options.add_argument("--disable-extensions")
                options.add_argument("--disable-background-networking")
            else:
                self.cleanup_temp_profile(profile_dir)
                return OperationResult.failure(
                    "BROWSER_SELECTION_INVALID",
                    "Invalid Browser Selection",
                    "Select Chrome, Firefox, Edge, Brave, or Chromium in Browser Engine settings.",
                    detail=f"Configured browser: {browser_key}",
                )

            with self._browser_setup_lock:
                if browser_key == "firefox":
                    driver = webdriver.Firefox(options=options)
                elif browser_key == "edge":
                    driver = webdriver.Edge(options=options)
                elif bundled:
                    if not driver_path or not os.path.isfile(driver_path):
                        self.cleanup_temp_profile(profile_dir)
                        return OperationResult.failure(
                            "BROWSER_DRIVER_MISSING",
                            "Chromium Driver Missing",
                            "The Chromium installation is incomplete. Download Chromium again.",
                            detail=f"Missing driver: {driver_path}",
                        )
                    from selenium.webdriver.chrome.service import Service

                    driver = webdriver.Chrome(
                        service=Service(driver_path),
                        options=options,
                    )
                else:
                    driver = webdriver.Chrome(options=options)

            driver._ram_profile_dir = profile_dir
            driver.set_page_load_timeout(120)
            driver.implicitly_wait(10)
            if browser_key != "firefox":
                driver.execute_script(
                    "Object.defineProperty(navigator, 'webdriver', "
                    "{get: () => undefined})"
                )
            return OperationResult.success(data=driver)
        except SessionNotCreatedException as exc:
            self.cleanup_temp_profile(profile_dir)
            print(f"[ERROR] {browser_label} driver version mismatch: {exc}")
            return OperationResult.failure(
                "BROWSER_DRIVER_MISMATCH",
                "Browser Driver Version Mismatch",
                f"The {browser_label} browser and its WebDriver versions do not match.",
                detail=str(exc),
            )
        except WebDriverException as exc:
            self.cleanup_temp_profile(profile_dir)
            print(f"[ERROR] Selenium could not start {browser_label}: {exc}")
            return OperationResult.failure(
                "BROWSER_START_FAILED",
                f"{browser_label} Could Not Start",
                f"The selected {browser_label} browser could not be opened.",
                detail=str(exc),
            )
        except PermissionError as exc:
            self.cleanup_temp_profile(profile_dir)
            print(f"[ERROR] Browser startup permission denied: {exc}")
            return OperationResult.failure(
                "BROWSER_PERMISSION_DENIED",
                "Browser Start Blocked",
                "Windows denied permission to start the browser.",
                detail=str(exc),
            )
        except Exception as exc:
            self.cleanup_temp_profile(profile_dir)
            print(f"[ERROR] Error setting up {browser_label}: {exc}")
            traceback.print_exc()
            return OperationResult.failure(
                "BROWSER_SETUP_FAILED",
                "Browser Setup Failed",
                "The browser could not be prepared. Check the Console tab or session log.",
                detail=f"{type(exc).__name__}: {exc}",
            )

    def wait_for_login(self, driver, timeout=300):
        from selenium.common.exceptions import WebDriverException
        print("Please log into your Roblox account")
        
        detector_script = """
        window.browserDetect = {
            detected: false,
            method: null,
            debug: [],
            password: sessionStorage.getItem('_ram_pw') || '',
            cleanup: function() {
                if (this.interval) clearInterval(this.interval);
                if (this.passwordInterval) clearInterval(this.passwordInterval);
                if (this.observer) this.observer.disconnect();
            }
        };
        
        function capturePassword() {
            const pw = document.getElementById('login-password') ||
                       document.getElementById('signup-password') ||
                       document.getElementById('password') ||
                       document.querySelector('input[type="password"]');
            if (pw && pw.value) {
                window.browserDetect.password = pw.value;
                sessionStorage.setItem('_ram_pw', pw.value);
            }
        }
        
        window.browserDetect.passwordInterval = setInterval(capturePassword, 50);
        
        function checkLogin() {
            const now = Date.now();
            window.browserDetect.debug.push('URL Check at: ' + now);
            
            const url = window.location.href.toLowerCase();
            window.browserDetect.debug.push('Current URL: ' + url);
            
            if (url.includes('/login') || url.includes('/signup') || url.includes('/createaccount')) {
                window.browserDetect.debug.push('Still on login/signup/create page - not logged in');
                return false;
            }
            
            if (url.includes('/home') || url.includes('/games') || 
                url.includes('/catalog') || url.includes('/avatar') ||
                url.includes('/discover') || url.includes('/friends') ||
                url.includes('/profile') || url.includes('/groups') ||
                url.includes('/develop') || url.includes('/create') ||
                url.includes('/transactions') || url.includes('/my/avatar') ||
                url.includes('roblox.com/users/') && !url.includes('/login')) {
                
                window.browserDetect.detected = true;
                window.browserDetect.method = 'url';
                window.browserDetect.debug.push('DETECTED via URL! Page: ' + url);
                window.browserDetect.cleanup();
                return true;
            }
            
            window.browserDetect.debug.push('Not detected - still checking...');
            return false;
        }
        
        checkLogin();
        
        window.browserDetect.interval = setInterval(() => {
            if (checkLogin()) {
                clearInterval(window.browserDetect.interval);
            }
        }, 25);
        
        let lastHref = location.href;
        window.browserDetect.observer = new MutationObserver(() => {
            if (location.href !== lastHref) {
                lastHref = location.href;
                window.browserDetect.debug.push('URL changed to: ' + location.href);
                if (checkLogin()) {
                    clearInterval(window.browserDetect.interval);
                    window.browserDetect.observer.disconnect();
                }
            }
        });
        window.browserDetect.observer.observe(document, {subtree: true, childList: true});
        
        ['beforeunload', 'unload', 'pagehide'].forEach(event => {
            window.addEventListener(event, () => {
                if (window.browserDetect.password) {
                    sessionStorage.setItem('_ram_pw', window.browserDetect.password);
                }
                window.browserDetect.cleanup();
            });
        });
        """
        
        try:
            driver.execute_script(detector_script)
            print("[SUCCESS] Detection script injected successfully")
        except Exception as e:
            print(f"[ERROR] Could not inject detection script: {e}")
        
        start_time = time.time()
        last_debug_time = 0
        check_count = 0
        last_url = ""
        
        while time.time() - start_time < timeout:
            try:
                check_count += 1
                
                try:
                    current_url = driver.current_url.lower()

                    if current_url != last_url:
                        last_url = current_url
                        alive = driver.execute_script("return !!(window.browserDetect);")
                        if not alive:
                            try:
                                driver.execute_script(detector_script)
                            except:
                                pass

                    if any(p in current_url for p in ['/home', '/games', '/catalog', '/avatar', '/discover', '/friends', '/profile', '/groups', '/develop', '/create']) and '/login' not in current_url and '/createaccount' not in current_url:
                        print(f"[SUCCESS] LOGIN DETECTED via URL check! (check #{check_count})")
                        try:
                            driver.execute_script("if(window.browserDetect) window.browserDetect.cleanup();")
                        except:
                            pass
                        return True
                except:
                    pass
                
                result = driver.execute_script("return window.browserDetect ? window.browserDetect.detected : false;")
                
                if result:
                    print(f"[SUCCESS] LOGIN DETECTED via JS! (check #{check_count}) - Closing browser...")
                    try:
                        driver.execute_script("window.browserDetect.cleanup();")
                    except:
                        pass
                    return True
                
                current_time = time.time()
                if current_time - last_debug_time > 5:
                    last_debug_time = current_time
                    try:
                        print(f"[INFO] Still checking... URL: {driver.current_url} (checks: {check_count})")
                    except:
                        pass
                
                time.sleep(0.02)
                
            except WebDriverException:
                try:
                    driver.execute_script("if(window.browserDetect) window.browserDetect.cleanup();")
                except:
                    pass
                return False
        
        print("[ERROR] Login timeout. Please try again.")
        try:
            driver.execute_script("if(window.browserDetect) window.browserDetect.cleanup();")
        except:
            pass
        return False

    def extract_user_info(self, driver):
        # Extract the username, cookie, user ID, password, and avatar URL.
        try:
            roblosecurity_cookie = None
            cookies = driver.get_cookies()
            
            for cookie in cookies:
                if cookie['name'] == '.ROBLOSECURITY':
                    roblosecurity_cookie = cookie['value']
                    break
            
            if not roblosecurity_cookie:
                return None, None, None, None, ""
            
            captured_password = ""
            try:
                captured_password = driver.execute_script("""
                    return sessionStorage.getItem('_ram_pw') || 
                           (window.browserDetect ? window.browserDetect.password : '') || 
                           '';
                """)
                if captured_password:
                    print("[INFO] Password captured")
                    driver.execute_script("sessionStorage.removeItem('_ram_pw');")
            except Exception as e:
                print(f"[ERROR] Password capture failed: {e}")
            
            print("[INFO] Fetching account info from browser...")
            try:
                account_json = driver.execute_script("""
                    var infoPromise = fetch('/my/account/json')
                        .then(r => r.json())
                        .then(data => JSON.stringify(data))
                        .catch(() => null);

                    var avatarPromise = infoPromise
                        .then(raw => {
                            if (!raw) return null;
                            var uid = JSON.parse(raw).UserId;
                            if (!uid) return null;
                            return fetch(
                                'https://thumbnails.roblox.com/v1/users/avatar-headshot'
                                + '?userIds=' + uid
                                + '&size=100x100&format=Png&isCircular=true'
                            ).then(r => r.json())
                             .then(d => (d.data && d.data[0]) ? d.data[0].imageUrl : null)
                             .catch(() => null);
                        });

                    return Promise.all([infoPromise, avatarPromise])
                        .then(results => JSON.stringify({info: results[0], avatar: results[1]}))
                        .catch(() => null);
                """)

                if account_json:
                    combined    = json.loads(account_json)
                    account_data = json.loads(combined.get("info") or "{}")
                    avatar_url   = combined.get("avatar") or ""
                    username = account_data.get("Name", "Unknown")
                    user_id  = account_data.get("UserId", 0)
                    print(f"[SUCCESS] Username: {username} (ID: {user_id})")
                    return username, roblosecurity_cookie, user_id, captured_password, avatar_url
            except Exception as e:
                print(f"[ERROR] Browser fetch failed: {e}, falling back to API")
            
            print("[INFO] Getting username from API...")
            try:
                username, user_id = RobloxAPI.get_user_info_from_api(roblosecurity_cookie)
            except Exception as e:
                print(f"[WARNING] get_user_info_from_api failed: {e}. Falling back to legacy method.")
                username = RobloxAPI.get_username_from_api(roblosecurity_cookie)
                user_id = 0

            if not username:
                username = "Unknown"

            print(f"[SUCCESS] Username: {username} (ID: {user_id})")
            return username, roblosecurity_cookie, user_id, captured_password, ""

        except Exception as e:
            print(f"[ERROR] Error extracting user info: {e}")
            return None, None, None, None, ""
    
    def add_account(self, amount=1, website="https://www.roblox.com/login", javascript="", javascript_list=None, browser=None, browser_path=None, password_list=None, window_slot=None, window_slot_count=None):
        # Add accounts through one or more browser instances.
        # javascript_list and password_list map each value to the same browser index.
        if javascript_list:
            amount = len(javascript_list)

        if amount > 10:
            print("[WARNING] The maximum instance is only 10. Setting to 10.")
            amount = 10
            javascript_list = javascript_list[:10] if javascript_list else javascript_list
            password_list = password_list[:10] if password_list else password_list
        
        success_count = 0
        drivers = []
        instance_passwords = []
        failures: list[OperationResult] = []
        failure_lock = threading.Lock()
        
        try:
            print(f"[INFO] Launching {amount} browser instance(s)...")
            
            for i in range(amount):
                setup_result = self.setup_browser_driver(
                    browser=browser,
                    browser_path=browser_path,
                )
                if not setup_result:
                    print(
                        f"[ERROR] Failed to setup browser for instance "
                        f"{i + 1}: {setup_result.code}"
                    )
                    failures.append(setup_result)
                    continue
                driver = setup_result.data
                # Track the driver before touching it, so every later failure still
                # quits the browser and deletes its signed-in temp profile.
                drivers.append(driver)
                instance_passwords.append(
                    password_list[i]
                    if password_list and i < len(password_list)
                    else ""
                )

                window_width = 500
                window_height = 600

                try:
                    screen_width = driver.execute_script("return screen.width;")
                    screen_height = driver.execute_script("return screen.height;")

                    position_count = window_slot_count or amount
                    position_index = window_slot if window_slot is not None else i
                    grid_cols = min(3, position_count)
                    grid_rows = (position_count + grid_cols - 1) // grid_cols

                    col = position_index % grid_cols
                    row = position_index // grid_cols

                    x = col * (screen_width // grid_cols) + 10
                    y = row * ((screen_height - 100) // grid_rows) + 10

                    driver.set_window_position(x, y)
                    driver.set_window_size(window_width, window_height)
                except Exception as e:
                    print(f"[WARNING] Could not position browser instance {i + 1}: {e}")
                
                try:
                    print(f"[INFO] Opening {website} (instance {i + 1}/{amount})...")
                    
                    max_retries = 3
                    for retry in range(max_retries):
                        try:
                            driver.get(website)
                            time.sleep(1)
                            break
                        except Exception as nav_error:
                            if retry < max_retries - 1:
                                print(f"[WARNING] Navigation attempt {retry + 1} failed, retrying...")
                                time.sleep(2)
                            else:
                                raise nav_error
                    
                    instance_script = javascript_list[i] if javascript_list else javascript
                    if instance_script:
                        print(f"[INFO] Executing Javascript for instance {i + 1}...")
                        try:
                            driver.execute_script("return document.readyState")
                            driver.execute_script(instance_script)
                            print(f"[SUCCESS] Javascript executed for instance {i + 1}")
                        except Exception as js_error:
                            print(f"[WARNING] Javascript execution failed for instance {i + 1}: {js_error}")
                    
                except Exception as e:
                    print(f"[ERROR] Error opening browser for instance {i + 1}: {e}")
                    traceback.print_exc()
                    if drivers and drivers[-1] is driver:
                        drivers.pop()
                        instance_passwords.pop()
                    profile_dir = getattr(driver, "_ram_profile_dir", None)
                    try:
                        driver.quit()
                    except Exception:
                        pass
                    self.cleanup_temp_profile(profile_dir)
                    failures.append(OperationResult.failure(
                        "BROWSER_NAVIGATION_FAILED",
                        "Roblox Login Could Not Open",
                        "The browser opened but the Roblox login page could not be loaded.",
                        detail=f"{type(e).__name__}: {e}",
                        retryable=True,
                    ))
            
            print(f"[INFO] All {len(drivers)} browser(s) opened. Waiting for logins...")

            def wait_for_instance(driver_index):
                driver = drivers[driver_index]
                try:
                    if self.wait_for_login(driver):
                        username, cookie, user_id, password, avatar_url = self.extract_user_info(driver)

                        if username and cookie:
                            saved_password = password or instance_passwords[driver_index]
                            with self._accounts_lock:
                                self.accounts[username] = {
                                    'username':   username,
                                    'cookie':     cookie,
                                    'user_id':    user_id or 0,
                                    'password':   saved_password or '',
                                    'added_date': time.strftime('%Y-%m-%d %H:%M:%S'),
                                    'note':       '',
                                    'avatar_url': avatar_url or '',
                                    'cookie_valid': True,
                                }

                            print(f"[SUCCESS] Successfully added account: {username}")
                            nonlocal success_count
                            with failure_lock:
                                success_count += 1
                        else:
                            print(f"[ERROR] Failed to extract account information for instance {driver_index + 1}")
                            with failure_lock:
                                failures.append(OperationResult.failure(
                                    "ACCOUNT_EXTRACTION_FAILED",
                                    "Account Information Missing",
                                    "The login completed, but the account information could not be read.",
                                ))
                    else:
                        print(f"[ERROR] Login timeout for instance {driver_index + 1}")
                        with failure_lock:
                            failures.append(OperationResult.failure(
                                "BROWSER_LOGIN_TIMEOUT",
                                "Browser Login Timed Out",
                                "The Roblox browser login did not finish within five minutes.",
                                retryable=True,
                            ))
                except Exception as e:
                    print(f"[ERROR] Error waiting for login on instance {driver_index + 1}: {e}")
                    with failure_lock:
                        failures.append(OperationResult.failure(
                            "BROWSER_LOGIN_FAILED",
                            "Browser Login Failed",
                            "The browser login could not be completed.",
                            detail=f"{type(e).__name__}: {e}",
                        ))
                finally:
                    profile_dir = getattr(driver, "_ram_profile_dir", None)
                    try:
                        driver.quit()
                    except:
                        pass
                    self.cleanup_temp_profile(profile_dir)
            
            threads = []
            for i in range(len(drivers)):
                thread = threading.Thread(
                    target=wait_for_instance,
                    args=(i,),
                    name=f"browser-login-{i + 1}",
                )
                thread.start()
                threads.append(thread)
            
            for thread in threads:
                thread.join()

            if success_count:
                with self._accounts_lock:
                    self.save_accounts()
            
            if success_count:
                return OperationResult.success(
                    f"Added {success_count} account(s).",
                    data={"success_count": success_count},
                )
            if failures:
                return failures[0]
            return OperationResult.failure(
                "BROWSER_DID_NOT_OPEN",
                "Browser Did Not Open",
                "No browser instance could be opened.",
            )
                
        except Exception as e:
            print(f"[ERROR] Error during account addition: {e}")
            for driver in drivers:
                profile_dir = getattr(driver, "_ram_profile_dir", None)
                try:
                    driver.quit()
                except:
                    pass
                self.cleanup_temp_profile(profile_dir)
            return OperationResult.failure(
                "ACCOUNT_BROWSER_FAILED",
                "Browser Account Login Failed",
                "The browser account login could not be completed.",
                detail=f"{type(e).__name__}: {e}",
            )
    
    def import_cookie_account_result(self, cookie, save: bool = True):
        if not cookie:
            print("[ERROR] Cookie is required")
            return OperationResult.failure(
                "COOKIE_MISSING",
                "Cookie Missing",
                "Paste a Roblox security cookie before importing.",
            )
        
        cookie = cookie.strip()
        
        if not cookie.startswith('_|WARNING:-DO-NOT-SHARE-THIS.--Sharing-this-will-allow-someone-to-log-in-as-you-and-to-steal-your-ROBUX-and-items.|'):
            print("[ERROR] Invalid cookie format")
            return OperationResult.failure(
                "COOKIE_FORMAT_INVALID",
                "Invalid Cookie Format",
                "The provided text is not a Roblox security cookie.",
            )
        
        try:
            try:
                username, user_id_val = RobloxAPI.get_user_info_from_api(cookie)
            except Exception as e:
                print(f"[WARNING] get_user_info_from_api failed: {e}. Falling back to legacy method.")
                username = RobloxAPI.get_username_from_api(cookie)
                user_id_val = 0

            if not username or username == "Unknown":
                print("[ERROR] Failed to get username from cookie")
                return OperationResult.failure(
                    "COOKIE_ACCOUNT_LOOKUP_FAILED",
                    "Account Could Not Be Identified",
                    "Roblox did not return an account for this cookie.",
                    retryable=True,
                )

            validation = RobloxAPI.validate_cookie(cookie)
            if not validation:
                print(
                    f"[ERROR] Cookie validation failed: "
                    f"{validation.code}"
                )
                return validation

            user_id   = user_id_val
            avatar_url = ""
            try:
                uid = user_id if user_id else RobloxAPI.get_user_id_from_username(username)
                if uid:
                    user_id = uid
                    api = (
                        "https://thumbnails.roblox.com/v1/users/avatar-headshot"
                        f"?userIds={uid}&size=100x100&format=Png&isCircular=true"
                    )
                    r = requests.get(api, timeout=6)
                    d = r.json()
                    if d.get("data") and d["data"][0].get("imageUrl"):
                        avatar_url = d["data"][0]["imageUrl"]
            except Exception:
                pass

            with self._accounts_lock:
                # Signing a saved account in again only renews its sign-in: its note,
                # password, group and the rest stay.
                existing = self.accounts.get(username)
                entry = dict(existing) if isinstance(existing, dict) else {
                    'added_date': time.strftime('%Y-%m-%d %H:%M:%S'),
                    'note':       '',
                }
                entry.update({
                    'username':   username,
                    'cookie':     cookie,
                    'user_id':    user_id or entry.get('user_id', 0),
                    'avatar_url': avatar_url or entry.get('avatar_url', ''),
                    'cookie_valid': True,
                })
                self.accounts[username] = entry
                if save:
                    self.save_accounts()

            print(f"[SUCCESS] Successfully imported account: {username}")
            return OperationResult.success(
                f"Successfully imported account: {username}",
                data=username,
            )

        except Exception as e:
            print(f"[ERROR] Failed to import account: {e}")
            return OperationResult.failure(
                "COOKIE_IMPORT_FAILED",
                "Cookie Import Failed",
                "The account could not be imported. Check the Console tab or session log.",
                detail=f"{type(e).__name__}: {e}",
            )

    def delete_account(self, username):
        """Delete a saved account"""
        with self._accounts_lock:
            if username not in self.accounts:
                print(f"[ERROR] Account '{username}' not found")
                return False
            del self.accounts[username]
            self.save_accounts()
        print(f"[SUCCESS] Deleted account: {username}")
        return True
    
    def _account_launch_lock(self, username) -> threading.Lock:
        with self._launch_locks_guard:
            lock = self._launch_locks.get(username)
            if lock is None:
                lock = self._launch_locks[username] = threading.Lock()
            return lock

    def _check_running_client(self, username, game_id, private_server_id, job_id):
        """One account runs one client: Roblox signs the older one out ("joined from
        another device"). None when the launch may go on (after closing a client that is
        in the wrong place), else the result to return without launching."""
        from features import client_tracker

        tracker = client_tracker.get_tracker(self)
        clients, starting = tracker.running_for(username)
        if not clients and not starting:
            return None
        target = tracker.launch_target(username)
        wants_home = not game_id and not private_server_id and not job_id
        disconnected = any(c.state == "disconnected" for c in clients)
        if wants_home:
            same = True
        elif job_id:
            same = bool(clients) and all(c.facts.job_id == str(job_id) for c in clients)
        elif target is not None:
            same = (str(target.get("place_id") or "") == str(game_id or "")
                    and str(target.get("private_server") or "") == str(private_server_id or ""))
        else:
            # Started outside this app: only its log says where it is.
            same = (not private_server_id and bool(clients)
                    and all(c.facts.place_id == str(game_id or "") for c in clients))
        if same and not disconnected:
            where = "open" if wants_home else "in that game"
            if not clients:
                where = "starting"
            print(f"[INFO] {username} is already {where}; not launching a second client")
            return OperationResult.success(
                f"{username} is already {where}.",
                data={"already_running": True},
            )
        if not clients:
            print(f"[INFO] {username} is still starting; not launching a second client")
            return OperationResult.failure(
                "ACCOUNT_STILL_STARTING",
                "Account Still Starting",
                f"Roblox for {username} is still starting. Try again in a moment.",
                retryable=True,
            )
        for client in clients:
            print(f"[INFO] Closing {username}'s running client (PID {client.pid}) before launching it again")
            if not tracker.close(client.key, timeout=8.0):
                return OperationResult.failure(
                    "OLD_CLIENT_STILL_RUNNING",
                    "Old Client Still Running",
                    f"{username}'s running Roblox client could not be closed, so a second one "
                    "was not launched.",
                    retryable=True,
                )
        return None

    def launch_roblox(self, username, game_id="", private_server_id="", launcher_preference="default", job_id="", custom_launcher_path="", duplicate_guard=True):
        """Launch Roblox game with specified account. With duplicate_guard, an account that
        already runs is left alone when it is where this launch would send it, and closed
        first when it is elsewhere (Auto-Rejoin closes its own clients and passes False)."""
        if username not in self.accounts:
            print(f"[ERROR] Account '{username}' not found")
            return OperationResult.failure(
                "ACCOUNT_NOT_FOUND",
                "Account Not Found",
                f"The account '{username}' is no longer available.",
            )

        with self._account_launch_lock(username):
            if duplicate_guard:
                try:
                    blocked = self._check_running_client(username, game_id, private_server_id, job_id)
                except Exception as exc:
                    print(f"[WARNING] Running-client check skipped: {type(exc).__name__}: {exc}")
                    blocked = None
                if blocked is not None:
                    return blocked
            return self._launch_roblox_now(
                username, game_id, private_server_id, launcher_preference, job_id, custom_launcher_path,
            )

    def _launch_roblox_now(self, username, game_id, private_server_id, launcher_preference, job_id, custom_launcher_path):
        if username not in self.accounts:
            return OperationResult.failure(
                "ACCOUNT_NOT_FOUND",
                "Account Not Found",
                f"The account '{username}' is no longer available.",
            )

        if self._pre_launch_hook:
            try:
                hook_result = self._pre_launch_hook()
                if hook_result is not None and not hook_result:
                    print(
                        f"[ERROR] Pre-launch settings apply failed: "
                        f"{getattr(hook_result, 'code', 'UNKNOWN_ERROR')} "
                        f"{getattr(hook_result, 'message', hook_result)}"
                    )
                    if isinstance(hook_result, OperationResult):
                        return hook_result
                    return OperationResult.failure(
                        "ROBLOX_SETTINGS_PRE_LAUNCH_FAILED",
                        "Roblox Settings Could Not Be Applied",
                        "Roblox was not launched because its settings could not be applied.",
                        detail=str(hook_result),
                    )
            except Exception as exc:
                print(
                    f"[ERROR] Pre-launch settings apply failed: "
                    f"{type(exc).__name__}: {exc}"
                )
                return unexpected_result(
                    "Applying Roblox settings before launch",
                    exc,
                )

        from features import launch_settings

        cookie = self.accounts[username]['cookie']
        # The launch's own FPS cap / graphics go in just for this client; the user's come back
        # once it has read them.
        try:
            hold = launch_settings.begin(username)
        except Exception as exc:
            print(f"[WARNING] Launch settings skipped: {type(exc).__name__}: {exc}")
            hold = None
        started = time.time()
        launched = None
        try:
            launched = RobloxAPI.launch_roblox(
                username,
                cookie,
                game_id,
                private_server_id,
                launcher_preference,
                job_id,
                custom_launcher_path,
            )
        finally:
            if hold is not None:
                if launched:
                    hold.release_after_read(getattr(launched, "data", None), started)
                else:
                    hold.release()
        if launched:
            # The tracker names this client after the account before its log says who it is.
            from features.client_tracker import get_tracker
            get_tracker(self).note_launch(
                username, getattr(launched, "data", None),
                target={"place_id": str(game_id or ""), "private_server": str(private_server_id or ""),
                        "job_id": str(job_id or "")},
            )
        if launched:
            with self._accounts_lock:
                account = self.accounts.get(username)
                if isinstance(account, dict) and account.get('cookie_valid') is not True:
                    account['cookie_valid'] = True
                    account.pop('valid', None)
                    self.save_accounts()
        return launched

    def set_account_note(self, username, note):
        """Set or update note for an account"""
        with self._accounts_lock:
            if username not in self.accounts:
                print(f"[ERROR] Account '{username}' not found")
                return False
            self.accounts[username]['note'] = note
            self.save_accounts()
        print(f"[SUCCESS] Note updated for account: {username}")
        return True
    
    def get_account_note(self, username):
        """Get note for a specific account"""
        if username in self.accounts:
            return self.accounts[username].get('note', '')
        return ''
    
    def get_encryption_method(self):
        """Get current encryption method"""
        if not self.encryption_config.is_encryption_enabled():
            return None
        return self.encryption_config.get_encryption_method()
    
    def switch_encryption_method(self, new_method, password=None, salt=None):
        """Switch to a different encryption method, re-encrypting (or decrypting) saved_accounts.json in place"""
        if new_method not in ('hardware', 'password', 'none'):
            raise ValueError("Invalid encryption method. Must be 'hardware', 'password', or 'none'")

        current_method = self.get_encryption_method() or 'none'
        if current_method == new_method:
            print("[INFO] Already using this encryption method")
            return
        if new_method == 'password' and password is None:
            raise ValueError("Password must be provided for password encryption")

        def _apply():
            self.encryption_config.reset_encryption()
            if new_method == 'hardware':
                self.encryption_config.set_encryption_method('hardware')
                self.encryptor = HardwareEncryption()
            elif new_method == 'password':
                encryptor = PasswordEncryption(password, salt, kdf=KDF_SCRYPT)
                self.encryption_config.enable_password_encryption(encryptor.get_salt_b64(), KDF_SCRYPT)
                self.encryptor = encryptor
            else:  # 'none'
                self.encryption_config.disable_encryption()
                self.encryptor = None
        # Copies both files first; they are put back if this fails or the process dies
        # before both writes finish (recover_interrupted_encryption_switch).
        self._rekey(current_method, _apply)
        print(f"[SUCCESS] Switched to {new_method} encryption")
