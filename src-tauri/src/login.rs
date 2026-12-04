//! Optional saved game login. Encrypted with Windows DPAPI, so only the same Windows user on the same
//! PC can read it. The client takes it through its -login and -password switches.
//! On Linux it is stored as is, in a file only the user can read: SteamOS's game mode has no keyring to use.

use serde::{Deserialize, Serialize};
use std::{fs, path::PathBuf};

const LOGIN_FILE: &str = "login.dat";

#[derive(Clone, Serialize, Deserialize)]
pub struct SavedLogin {
    pub account: String,
    pub password: String,
}

/// Every saved account (testers have several) and the one Play logs in with.
#[derive(Default, Serialize, Deserialize)]
struct LoginStore {
    accounts: Vec<SavedLogin>,
    current: String,
}

impl LoginStore {
    /// Reads the file's JSON: a store, or the single login launchers before 0.8.16 wrote.
    fn parse(plain: &[u8]) -> Self {
        if let Ok(single) = serde_json::from_slice::<SavedLogin>(plain) {
            return Self { current: single.account.clone(), accounts: vec![single] };
        }
        serde_json::from_slice(plain).unwrap_or_default()
    }

    fn position(&self, account: &str) -> Option<usize> {
        self.accounts.iter().position(|saved| saved.account.eq_ignore_ascii_case(account))
    }

    fn current(&self) -> Option<&SavedLogin> {
        self.position(&self.current).map(|index| &self.accounts[index]).or(self.accounts.first())
    }

    /// Adds the account or replaces its password, and makes it the current one.
    fn save(&mut self, login: SavedLogin) {
        self.current = login.account.clone();
        match self.position(&login.account) {
            Some(index) => self.accounts[index] = login,
            None => self.accounts.push(login),
        }
    }

    /// Forgets the current account; the first one left becomes current.
    fn remove_current(&mut self) {
        if let Some(index) = self.current().and_then(|saved| self.position(&saved.account)) {
            self.accounts.remove(index);
        }
        self.current = self.accounts.first().map(|saved| saved.account.clone()).unwrap_or_default();
    }
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct SavedLoginView {
    account: String,
    has_password: bool,
    accounts: Vec<String>,
}

fn login_path() -> Result<PathBuf, String> {
    Ok(crate::app_data_dir()?.join(LOGIN_FILE))
}

fn read_store() -> LoginStore {
    let plain = login_path().ok().and_then(|path| fs::read(path).ok()).and_then(|data| dpapi::unprotect(&data).ok());
    plain.map(|plain| LoginStore::parse(&plain)).unwrap_or_default()
}

fn write_store(store: &LoginStore) -> Result<(), String> {
    if store.accounts.is_empty() {
        return clear_file();
    }
    let plain = serde_json::to_vec(store).map_err(|error| error.to_string())?;
    let encrypted = dpapi::protect(&plain)?;
    let path = login_path()?;
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).map_err(|error| format!("Could not create the settings folder: {error}"))?;
    }
    write_private(&path, &encrypted).map_err(|error| format!("Could not save the login: {error}"))
}

/// The login Play uses.
pub fn load() -> Option<SavedLogin> {
    read_store().current().cloned()
}

#[tauri::command]
pub fn get_saved_login() -> SavedLoginView {
    let store = read_store();
    let accounts = store.accounts.iter().map(|saved| saved.account.clone()).collect();
    match store.current() {
        Some(saved) => SavedLoginView { account: saved.account.clone(), has_password: !saved.password.is_empty(), accounts },
        None => SavedLoginView { account: String::new(), has_password: false, accounts },
    }
}

#[tauri::command]
pub fn save_game_login(account: String, password: String) -> Result<(), String> {
    let account = account.trim().to_string();
    if account.is_empty() || password.is_empty() {
        return Err("Enter both the account and the password.".to_string());
    }
    let mut store = read_store();
    store.save(SavedLogin { account, password });
    write_store(&store)
}

/// Makes a saved account the one Play logs in with.
#[tauri::command]
pub fn select_game_account(account: String) -> Result<(), String> {
    let mut store = read_store();
    let index = store.position(account.trim()).ok_or_else(|| format!("No saved password for {account}."))?;
    store.current = store.accounts[index].account.clone();
    write_store(&store)
}

#[cfg(windows)]
fn write_private(path: &std::path::Path, data: &[u8]) -> std::io::Result<()> {
    fs::write(path, data)
}

#[cfg(not(windows))]
fn write_private(path: &std::path::Path, data: &[u8]) -> std::io::Result<()> {
    use std::io::Write;
    use std::os::unix::fs::OpenOptionsExt;
    // The mode only applies to a new file, so an older one is replaced rather than rewritten.
    match fs::remove_file(path) {
        Err(error) if error.kind() != std::io::ErrorKind::NotFound => return Err(error),
        _ => {}
    }
    fs::OpenOptions::new().write(true).create_new(true).mode(0o600).open(path)?.write_all(data)
}

/// Forgets the current account and keeps the others.
#[tauri::command]
pub fn clear_game_login() -> Result<(), String> {
    let mut store = read_store();
    store.remove_current();
    write_store(&store)
}

fn clear_file() -> Result<(), String> {
    match fs::remove_file(login_path()?) {
        Ok(()) => Ok(()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(format!("Could not remove the saved login: {error}")),
    }
}

#[cfg(windows)]
mod dpapi {
    use std::ptr::{null, null_mut};
    use windows_sys::Win32::Foundation::LocalFree;
    use windows_sys::Win32::Security::Cryptography::{
        CryptProtectData, CryptUnprotectData, CRYPTPROTECT_UI_FORBIDDEN, CRYPT_INTEGER_BLOB,
    };

    fn input(data: &[u8]) -> CRYPT_INTEGER_BLOB {
        CRYPT_INTEGER_BLOB { cbData: data.len() as u32, pbData: data.as_ptr() as *mut u8 }
    }

    unsafe fn take(output: CRYPT_INTEGER_BLOB) -> Vec<u8> {
        let bytes = std::slice::from_raw_parts(output.pbData, output.cbData as usize).to_vec();
        LocalFree(output.pbData as _);
        bytes
    }

    pub fn protect(data: &[u8]) -> Result<Vec<u8>, String> {
        let source = input(data);
        let mut output = CRYPT_INTEGER_BLOB { cbData: 0, pbData: null_mut() };
        let done = unsafe {
            CryptProtectData(&source, null(), null(), null(), null(), CRYPTPROTECT_UI_FORBIDDEN, &mut output)
        };
        if done == 0 {
            return Err("Windows could not encrypt the login.".to_string());
        }
        Ok(unsafe { take(output) })
    }

    pub fn unprotect(data: &[u8]) -> Result<Vec<u8>, String> {
        let source = input(data);
        let mut output = CRYPT_INTEGER_BLOB { cbData: 0, pbData: null_mut() };
        let done = unsafe {
            CryptUnprotectData(&source, null_mut(), null(), null(), null(), CRYPTPROTECT_UI_FORBIDDEN, &mut output)
        };
        if done == 0 {
            return Err("Windows could not decrypt the login.".to_string());
        }
        Ok(unsafe { take(output) })
    }
}

#[cfg(not(windows))]
mod dpapi {
    pub fn protect(data: &[u8]) -> Result<Vec<u8>, String> {
        Ok(data.to_vec())
    }

    pub fn unprotect(data: &[u8]) -> Result<Vec<u8>, String> {
        Ok(data.to_vec())
    }
}

#[cfg(test)]
mod store_tests {
    use super::{LoginStore, SavedLogin};

    fn login(account: &str, password: &str) -> SavedLogin {
        SavedLogin { account: account.to_string(), password: password.to_string() }
    }

    #[test]
    fn old_single_login_still_loads() {
        let store = LoginStore::parse(br#"{"account":"tester","password":"pw"}"#);
        assert_eq!(store.current().unwrap().account, "tester");
        assert_eq!(store.accounts.len(), 1);
    }

    #[test]
    fn accounts_are_added_switched_and_forgotten() {
        let mut store = LoginStore::default();
        store.save(login("one", "a"));
        store.save(login("two", "b"));
        assert_eq!(store.current().unwrap().account, "two");
        store.save(login("ONE", "c"));
        assert_eq!(store.accounts.len(), 2);
        assert_eq!(store.current().unwrap().password, "c");
        let plain = serde_json::to_vec(&store).unwrap();
        let mut store = LoginStore::parse(&plain);
        assert_eq!(store.current().unwrap().account, "ONE");
        store.remove_current();
        assert_eq!(store.current().unwrap().account, "two");
        store.remove_current();
        assert!(store.current().is_none());
    }
}

#[cfg(all(test, windows))]
mod tests {
    use super::dpapi;

    #[test]
    fn dpapi_round_trip() {
        let encrypted = dpapi::protect(b"secret").unwrap();
        assert!(!encrypted.windows(6).any(|part| part == b"secret"));
        assert_eq!(dpapi::unprotect(&encrypted).unwrap(), b"secret");
    }
}
