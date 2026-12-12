//! Host-owned import of clipboard/file-picker bytes into a project. The opened
//! project directory is the sole filesystem authority used by this command.
use base64::Engine;
use cap_std::ambient_authority;
use cap_std::fs::{Dir, OpenOptions};
use serde::Serialize;
use std::io::Write;
use std::path::Path;

const MAX_BYTES: usize = 20 * 1024 * 1024;
const MAX_DRAFT_BYTES: usize = 50 * 1024 * 1024;
const MAX_DRAFT_FILES: usize = 10;
const ROOT: &str = "2_Data/ChatAttachments";

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ImportedAttachment {
    pub rel_path: String,
    pub name: String,
    pub bytes: usize,
}

fn safe_name(raw: &str) -> Result<String, String> {
    let name = raw.trim();
    if name.is_empty()
        || name == "."
        || name == ".."
        || name.len() > 200
        || name.chars().any(|c| {
            c.is_control() || matches!(c, '/' | '\\' | ':' | '<' | '>' | '"' | '|' | '?' | '*')
        })
    {
        return Err("invalid_file_name".into());
    }
    let ext = Path::new(name)
        .extension()
        .and_then(|s| s.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    if ![
        "png", "jpg", "jpeg", "pdf", "txt", "md", "csv", "xlsx", "docx", "pptx",
    ]
    .contains(&ext.as_str())
    {
        return Err("unsupported_file_type".into());
    }
    Ok(name.to_string())
}

fn ensure_plain_dir(parent: &Dir, name: &str) -> Result<Dir, String> {
    match parent.symlink_metadata(name) {
        Ok(meta) if !meta.file_type().is_dir() || meta.file_type().is_symlink() => {
            return Err("unsafe_destination".into());
        }
        Ok(_) => {}
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => {
            parent
                .create_dir(name)
                .map_err(|e| format!("create_directory: {e}"))?;
        }
        Err(err) => return Err(format!("inspect_directory: {err}")),
    }
    parent
        .open_dir(name)
        .map_err(|e| format!("open_directory: {e}"))
}

fn temp_options() -> OpenOptions {
    let mut options = OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(windows)]
    {
        // Publication renames this handle, which needs DELETE access.
        use cap_std::fs::OpenOptionsExt;
        use windows::Win32::Storage::FileSystem::{DELETE, FILE_GENERIC_WRITE};
        options.access_mode(FILE_GENERIC_WRITE.0 | DELETE.0);
    }
    options
}

/// Makes `data` appear under `name` only once it is complete and synced, never
/// replaces an existing file, and leaves no `.partial` behind on any path.
/// Errors are prefixed with the failed stage (`create_temp` / `write_attachment`
/// / `publish_attachment`), which the refusal log reports as `reason=`.
fn write_no_clobber(folder: &Dir, name: &str, data: &[u8]) -> Result<(), String> {
    let mut file = folder
        .open_with(".partial", &temp_options())
        .map_err(|e| format!("create_temp: {e}"))?;
    let result = file
        .write_all(data)
        .and_then(|_| file.sync_all())
        .map_err(|e| format!("write_attachment: {e}"))
        .and_then(|_| publish(folder, &file, name).map_err(|e| format!("publish_attachment: {e}")));
    drop(file);
    if result.is_err() {
        // The final name was never created, so only the temp remains.
        let _ = folder.remove_file(".partial");
    }
    result
}

/// Gives the written `.partial` its final name without ever replacing an
/// existing file. On success the temp name is gone on every OS.
/// Unix links the final name (rename would replace it), then drops the temp name.
#[cfg(unix)]
fn publish(folder: &Dir, _temp: &cap_std::fs::File, name: &str) -> std::io::Result<()> {
    folder.hard_link(".partial", folder, name)?;
    if let Err(err) = folder.remove_file(".partial") {
        log::warn!("chat_attachment status=cleanup_failed error={err}");
    }
    Ok(())
}

/// Windows renames the open temp handle in place (a bare name stays in the
/// same directory) with replacement disabled, so it also works on volumes
/// without hard links such as Box Drive (#159). No path is re-resolved.
#[cfg(windows)]
fn publish(_folder: &Dir, temp: &cap_std::fs::File, name: &str) -> std::io::Result<()> {
    use std::os::windows::io::AsRawHandle;
    use windows::Win32::Foundation::HANDLE;
    use windows::Win32::Storage::FileSystem::{
        FileRenameInfo, SetFileInformationByHandle, FILE_RENAME_INFO,
    };
    let wide: Vec<u16> = name.encode_utf16().collect();
    let size = std::mem::offset_of!(FILE_RENAME_INFO, FileName) + (wide.len() + 1) * 2;
    // Zeroed and 8-byte aligned: ReplaceIfExists=false, RootDirectory=NULL, NUL-terminated.
    let mut buffer = vec![0u64; size.div_ceil(8)];
    let info = buffer.as_mut_ptr().cast::<FILE_RENAME_INFO>();
    unsafe {
        (*info).FileNameLength = (wide.len() * 2) as u32;
        std::ptr::copy_nonoverlapping(
            wide.as_ptr(),
            std::ptr::addr_of_mut!((*info).FileName).cast::<u16>(),
            wide.len(),
        );
        SetFileInformationByHandle(
            HANDLE(temp.as_raw_handle()),
            FileRenameInfo,
            info.cast(),
            size as u32,
        )
    }
    .map_err(|err| {
        // Unwrap HRESULT_FROM_WIN32 so the log and ErrorKind carry e.g. 183 (already exists).
        let code = err.code().0 as u32;
        let code = if code & 0xFFFF_0000 == 0x8007_0000 {
            code & 0xFFFF
        } else {
            code
        };
        std::io::Error::from_raw_os_error(code as i32)
    })
}

fn import_bytes(
    project_dir: &str,
    import_id: &str,
    raw_name: &str,
    data: &[u8],
) -> Result<ImportedAttachment, String> {
    if import_id.len() != 36
        || !import_id.chars().enumerate().all(|(i, c)| {
            if [8, 13, 18, 23].contains(&i) {
                c == '-'
            } else {
                c.is_ascii_hexdigit()
            }
        })
    {
        return Err("invalid_import_id".into());
    }
    if data.is_empty() || data.len() > MAX_BYTES {
        return Err("attachment_size_out_of_range".into());
    }
    let name = safe_name(raw_name)?;
    let project = Dir::open_ambient_dir(project_dir, ambient_authority())
        .map_err(|e| format!("open_project: {e}"))?;
    let data_dir = ensure_plain_dir(&project, "2_Data")?;
    let attachments = ensure_plain_dir(&data_dir, "ChatAttachments")?;
    // ID is the stable retry key; each accepted import occupies one immutable directory.
    let folder = match attachments.create_dir(import_id) {
        Ok(()) => ensure_plain_dir(&attachments, import_id)?,
        Err(err) if err.kind() == std::io::ErrorKind::AlreadyExists => {
            let dir = ensure_plain_dir(&attachments, import_id)?;
            match dir.symlink_metadata(&name) {
                Ok(meta) if !meta.file_type().is_file() || meta.file_type().is_symlink() => {
                    return Err("unsafe_destination".into());
                }
                Ok(_) => {}
                Err(err) if err.kind() == std::io::ErrorKind::NotFound => {}
                Err(err) => return Err(format!("inspect_import: {err}")),
            }
            match dir.read(&name) {
                Ok(existing) => {
                    if existing != data {
                        return Err("import_id_conflict".into());
                    }
                    return Ok(ImportedAttachment {
                        rel_path: format!("{ROOT}/{import_id}/{name}"),
                        name,
                        bytes: data.len(),
                    });
                }
                Err(err) if err.kind() == std::io::ErrorKind::NotFound => {
                    if dir
                        .entries()
                        .map_err(|e| format!("inspect_import: {e}"))?
                        .any(|entry| {
                            entry
                                .map(|item| item.file_name().to_string_lossy() != ".partial")
                                .unwrap_or(true)
                        })
                    {
                        return Err("import_id_conflict".into());
                    }
                    if dir
                        .try_exists(".partial")
                        .map_err(|e| format!("inspect_temp: {e}"))?
                    {
                        return Err("import_in_progress".into());
                    }
                    dir
                }
                Err(err) => return Err(format!("inspect_import: {err}")),
            }
        }
        Err(err) => return Err(format!("create_import: {err}")),
    };
    write_no_clobber(&folder, &name, data)?;
    log::info!(
        "chat_attachment status=saved import_id={import_id} bytes={}",
        data.len()
    );
    Ok(ImportedAttachment {
        rel_path: format!("{ROOT}/{import_id}/{name}"),
        name,
        bytes: data.len(),
    })
}

#[tauri::command]
pub fn import_chat_attachment(
    project_dir: String,
    import_id: String,
    name: String,
    data_base64: String,
    draft_count: usize,
    draft_bytes: usize,
) -> Result<ImportedAttachment, String> {
    if draft_count == 0 || draft_count > MAX_DRAFT_FILES || draft_bytes > MAX_DRAFT_BYTES {
        return Err("attachment_draft_limit_exceeded".into());
    }
    if data_base64.len() > ((MAX_BYTES + 2) / 3) * 4 + 4 {
        return Err("attachment_size_out_of_range".into());
    }
    let data = base64::engine::general_purpose::STANDARD
        .decode(data_base64)
        .map_err(|_| "invalid_attachment_data".to_string())?;
    if data.len() > draft_bytes {
        return Err("attachment_draft_limit_exceeded".into());
    }
    let result = import_bytes(&project_dir, &import_id, &name, &data);
    if let Err(reason) = &result {
        let safe_id = if import_id.len() == 36
            && import_id
                .bytes()
                .all(|byte| byte.is_ascii_hexdigit() || byte == b'-')
        {
            import_id.as_str()
        } else {
            "invalid"
        };
        let code = reason.split(':').next().unwrap_or("import_failed");
        log::warn!(
            "chat_attachment status=refused import_id={safe_id} reason={code} error={reason:?}"
        );
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn immutable_import_and_retry() {
        let root = std::env::temp_dir().join(format!("doggies-attachment-{}", std::process::id()));
        std::fs::create_dir_all(&root).unwrap();
        let id = "11111111-2222-3333-4444-555555555555";
        let path = root.to_str().unwrap();
        let first = import_bytes(path, id, "売上.csv", b"a,b\n1,2\n").unwrap();
        assert_eq!(first.rel_path, format!("{ROOT}/{id}/売上.csv"));
        assert!(!root.join(ROOT).join(id).join(".partial").exists());
        assert_eq!(
            import_bytes(path, id, "売上.csv", b"a,b\n1,2\n")
                .unwrap()
                .rel_path,
            first.rel_path
        );
        assert_eq!(
            import_bytes(path, id, "売上.csv", b"changed")
                .err()
                .unwrap(),
            "import_id_conflict"
        );
        assert_eq!(
            import_bytes(path, id, "別名.csv", b"x").unwrap_err(),
            "import_id_conflict"
        );
        let second_id = "22222222-3333-4444-5555-666666666666";
        let second = import_bytes(path, second_id, "売上.csv", b"other").unwrap();
        assert_ne!(first.rel_path, second.rel_path);
        assert_eq!(
            std::fs::read(root.join(first.rel_path)).unwrap(),
            b"a,b\n1,2\n"
        );
        assert!(import_bytes(path, id, "../evil.csv", b"x").is_err());
        std::fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn incomplete_import_is_never_published() {
        let root =
            std::env::temp_dir().join(format!("doggies-attachment-partial-{}", std::process::id()));
        let id = "11111111-2222-3333-4444-555555555555";
        let folder = root.join(ROOT).join(id);
        std::fs::create_dir_all(&folder).unwrap();
        std::fs::write(folder.join(".partial"), b"half").unwrap();
        assert_eq!(
            import_bytes(root.to_str().unwrap(), id, "x.txt", b"complete").unwrap_err(),
            "import_in_progress"
        );
        assert!(!folder.join("x.txt").exists());
        std::fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn write_never_replaces_an_existing_final_file() {
        let root =
            std::env::temp_dir().join(format!("doggies-attachment-clobber-{}", std::process::id()));
        std::fs::create_dir_all(&root).unwrap();
        let folder = Dir::open_ambient_dir(&root, ambient_authority()).unwrap();
        // Another writer already holds the final name.
        std::fs::write(root.join("x.txt"), b"original").unwrap();
        let err = write_no_clobber(&folder, "x.txt", b"new").unwrap_err();
        assert!(err.starts_with("publish_attachment: "), "{err}");
        assert_eq!(std::fs::read(root.join("x.txt")).unwrap(), b"original");
        assert!(!root.join(".partial").exists());
        std::fs::remove_file(root.join("x.txt")).unwrap();
        write_no_clobber(&folder, "x.txt", b"new").unwrap();
        assert_eq!(std::fs::read(root.join("x.txt")).unwrap(), b"new");
        assert!(!root.join(".partial").exists());
        std::fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn rejects_oversize_draft_before_copy() {
        let data = base64::engine::general_purpose::STANDARD.encode(b"x");
        let result = import_chat_attachment(
            std::env::temp_dir().to_string_lossy().into_owned(),
            "11111111-2222-3333-4444-555555555555".into(),
            "x.txt".into(),
            data,
            11,
            1,
        );
        assert_eq!(result.unwrap_err(), "attachment_draft_limit_exceeded");
    }
    #[cfg(unix)]
    #[test]
    fn rejects_destination_symlink() {
        let root =
            std::env::temp_dir().join(format!("doggies-attachment-link-{}", std::process::id()));
        std::fs::create_dir_all(&root).unwrap();
        std::os::unix::fs::symlink(std::env::temp_dir(), root.join("2_Data")).unwrap();
        assert_eq!(
            import_bytes(
                root.to_str().unwrap(),
                "11111111-2222-3333-4444-555555555555",
                "x.txt",
                b"x"
            )
            .err()
            .unwrap(),
            "unsafe_destination"
        );
        std::fs::remove_dir_all(root).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn rejects_import_and_final_file_symlinks() {
        let root = std::env::temp_dir().join(format!(
            "doggies-attachment-deep-link-{}",
            std::process::id()
        ));
        let base = root.join(ROOT);
        std::fs::create_dir_all(&base).unwrap();
        let id = "11111111-2222-3333-4444-555555555555";
        std::os::unix::fs::symlink(std::env::temp_dir(), base.join(id)).unwrap();
        assert_eq!(
            import_bytes(root.to_str().unwrap(), id, "x.txt", b"x").unwrap_err(),
            "unsafe_destination"
        );
        std::fs::remove_file(base.join(id)).unwrap();
        std::fs::create_dir(base.join(id)).unwrap();
        let outside = root.join("outside.txt");
        std::fs::write(&outside, b"x").unwrap();
        std::os::unix::fs::symlink(&outside, base.join(id).join("x.txt")).unwrap();
        assert_eq!(
            import_bytes(root.to_str().unwrap(), id, "x.txt", b"x").unwrap_err(),
            "unsafe_destination"
        );
        assert_eq!(std::fs::read(&outside).unwrap(), b"x");
        std::fs::remove_dir_all(root).unwrap();
    }
}
