import io
import hashlib
import zipfile
import threading
from datetime import datetime, timedelta

import streamlit as st
from PIL import Image

st.set_page_config(page_title="NoteBridge", layout="wide")

# ==============================
# Cross-session shared store
# ==============================
@st.cache_resource
def get_store():
    # A single, process-wide store shared by all sessions while the app is running.
    # Structure:
    # store["vault"][code] = {
    #   "passhash": str,
    #   "note": {
    #       "text": str,
    #       "expires_at": datetime|None,
    #       "destroy_on_read": bool
    #   },
    #   "files": {
    #       "items": [{"name":str,"data":bytes,"mime":str,"size":int,"ts":str}],
    #       "expires_at": datetime|None,
    #       "destroy_on_read": bool
    #   },
    #   "created_at": str
    # }
    return {
        "vault": {},
        "lock": threading.Lock()
    }

store = get_store()

# ==============================
# Helpers
# ==============================
def now():
    return datetime.now()

def sha256(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()

def human_size(num_bytes: int) -> str:
    units = ["B", "KB", "MB", "GB", "TB"]
    size = float(num_bytes)
    for u in units:
        if size < 1024 or u == "TB":
            return f"{size:.1f} {u}"
        size /= 1024.0

def is_image_mime(mime: str) -> bool:
    return (mime or "").startswith("image/")

def make_zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for item in files:
            zf.writestr(item["name"], item["data"])
    buf.seek(0)
    return buf

def get_entry(code: str):
    return store["vault"].get(code)

def ensure_entry(code: str, passhash: str):
    # Create a fresh entry
    return {
        "passhash": passhash,
        "note": {"text": "", "expires_at": None, "destroy_on_read": False},
        "files": {"items": [], "expires_at": None, "destroy_on_read": False},
        "created_at": now().isoformat(timespec="seconds"),
    }

def create_or_update_note(code: str, passhash: str, text: str,
                          expires_at, destroy_on_read: bool):
    with store["lock"]:
        entry = store["vault"].get(code)
        if entry is None:
            entry = ensure_entry(code, passhash)
            store["vault"][code] = entry
            created = True
        else:
            created = False
            if entry["passhash"] != passhash:
                return "auth_failed"

        entry["note"]["text"] = text or ""
        entry["note"]["expires_at"] = expires_at
        entry["note"]["destroy_on_read"] = bool(destroy_on_read)
        return "created" if created else "updated"

def create_or_append_files(code: str, passhash: str, new_files: list,
                           expires_at, destroy_on_read: bool):
    with store["lock"]:
        entry = store["vault"].get(code)
        if entry is None:
            entry = ensure_entry(code, passhash)
            store["vault"][code] = entry
            created = True
        else:
            created = False
            if entry["passhash"] != passhash:
                return "auth_failed"

        if new_files:
            entry["files"]["items"].extend(new_files)
        # Update expiry/settings on every save for clarity
        entry["files"]["expires_at"] = expires_at
        entry["files"]["destroy_on_read"] = bool(destroy_on_read)
        return "created" if created else "updated"

def check_auth(code: str, passphrase: str) -> bool:
    entry = get_entry(code)
    if not entry:
        return False
    return entry["passhash"] == sha256(passphrase)

def expired(dt: datetime | None) -> bool:
    return (dt is not None) and (now() > dt)

def prune_if_expired(entry, section: str):
    """
    section: 'note' or 'files'
    Returns tuple (status, message)
      - 'expired' if expired and cleared
      - 'empty' if nothing present
      - 'ok' otherwise
    """
    if section == "note":
        note = entry["note"]
        if not (note and (note["text"] or "").strip()):
            return "empty", ""
        if expired(note["expires_at"]):
            note["text"] = ""
            note["expires_at"] = None
            note["destroy_on_read"] = False
            return "expired", "Note expired and has been cleared."
        return "ok", ""
    else:
        files = entry["files"]
        if not (files and files["items"]):
            return "empty", ""
        if expired(files["expires_at"]):
            files["items"] = []
            files["expires_at"] = None
            files["destroy_on_read"] = False
            return "expired", "Files expired and have been cleared."
        return "ok", ""

def destroy_after_read(entry, section: str):
    if section == "note":
        entry["note"]["text"] = ""
        entry["note"]["expires_at"] = None
        entry["note"]["destroy_on_read"] = False
    else:
        entry["files"]["items"] = []
        entry["files"]["expires_at"] = None
        entry["files"]["destroy_on_read"] = False

def expiry_from_choice(choice: str, custom_minutes: int | None):
    """
    choice in {"Off","10 minutes","1 hour","24 hours","Custom..."}
    Returns datetime|None
    """
    if choice == "Off":
        return None
    if choice == "10 minutes":
        return now() + timedelta(minutes=10)
    if choice == "1 hour":
        return now() + timedelta(hours=1)
    if choice == "24 hours":
        return now() + timedelta(hours=24)
    if choice == "Custom...":
        if custom_minutes and custom_minutes > 0:
            return now() + timedelta(minutes=int(custom_minutes))
        else:
            return None
    return None

# ==============================
# UI
# ==============================
st.title("📝🔐 NoteBridge")
st.caption(
    "Save **notes** and **images/files** under a **Code + Passphrase**, then access them from any device that can reach this app. "
    "Data lives in-memory on this running server (cleared on restart)."
)

with st.sidebar:
    st.subheader("How it works")
    st.write(
        "- Data is stored **in-memory** (not uploaded anywhere).\n"
        "- Use the same **Code + Passphrase** on any device to fetch your content.\n"
        "- Auto-expire and one-time destruct are available per section."
    )
    st.markdown("---")
    st.write(f"Active codes in memory: **{len(store['vault'])}**")

tab_notes, tab_files = st.tabs(["✍️ Notes", "🖼️ Images / Files"])

# --------------------------
# NOTES
# --------------------------
with tab_notes:
    st.header("Notes via Code + Passphrase")
    col_save, col_fetch = st.columns(2, gap="large")

    with col_save:
        st.subheader("Save / Update Note")
        code_s = st.text_input("Code (create or overwrite if passphrase matches)", key="note_code_save")
        pass_s = st.text_input("Passphrase", type="password", key="note_pass_save")
        text_s = st.text_area("Your note", height=240, key="note_text_save")

        st.markdown("**Auto-expire**")
        exp_choice = st.selectbox(
            "Choose expiry window",
            ["Off", "10 minutes", "1 hour", "24 hours", "Custom..."],
            index=0,
            key="note_exp_choice"
        )
        custom_mins = None
        if exp_choice == "Custom...":
            custom_mins = st.number_input("Custom expiry (minutes)", min_value=1, step=1, key="note_custom_minutes")

        destroy_note = st.checkbox("Destroy note after 1st successful read", key="note_destroy_checkbox")

        if st.button("💾 Save / Update Note", type="primary", use_container_width=True, key="btn_note_save"):
            if not code_s or not pass_s:
                st.warning("Please provide both **Code** and **Passphrase**.")
            else:
                expires_at = expiry_from_choice(exp_choice, custom_mins)
                status = create_or_update_note(
                    code=code_s,
                    passhash=sha256(pass_s),
                    text=text_s,
                    expires_at=expires_at,
                    destroy_on_read=destroy_note
                )
                if status == "auth_failed":
                    st.error("Authentication failed. Code exists but passphrase is incorrect.")
                elif status == "created":
                    st.success("✅ Created new note entry for this Code.")
                else:
                    st.success("✅ Updated note for this Code.")

    with col_fetch:
        st.subheader("Access / Download Note")
        code_f = st.text_input("Code", key="note_code_fetch")
        pass_f = st.text_input("Passphrase", type="password", key="note_pass_fetch")
        if st.button("🔓 Fetch Note", use_container_width=True, key="btn_note_fetch"):
            if not code_f or not pass_f:
                st.warning("Please provide both **Code** and **Passphrase**.")
            else:
                if not check_auth(code_f, pass_f):
                    st.error("Invalid Code or Passphrase.")
                else:
                    entry = get_entry(code_f)
                    # Expiry check & prune
                    status, msg = prune_if_expired(entry, "note")
                    if status == "expired":
                        st.info(msg)

                    note_txt = (entry["note"]["text"] or "").strip()
                    if note_txt:
                        st.success("✅ Note fetched.")
                        st.code(note_txt, language="markdown")
                        st.download_button(
                            "⬇️ Download note (.txt)",
                            data=note_txt.encode("utf-8"),
                            file_name=f"note_{code_f}_{now().strftime('%Y%m%d_%H%M%S')}.txt",
                            mime="text/plain",
                            use_container_width=True,
                        )
                        if entry["note"]["destroy_on_read"]:
                            destroy_after_read(entry, "note")
                            st.warning("☠️ One-time read: the note has been destroyed after this fetch.")
                    else:
                        st.info("No note saved for this Code yet.")

# --------------------------
# FILES
# --------------------------
with tab_files:
    st.header("Images / Files via Code + Passphrase")
    col_up, col_get = st.columns(2, gap="large")

    with col_up:
        st.subheader("Upload / Append Files")
        code_fu = st.text_input("Code (create or append if passphrase matches)", key="file_code_save")
        pass_fu = st.text_input("Passphrase", type="password", key="file_pass_save")
        uploads = st.file_uploader(
            "Upload images or files",
            type=[
                "png", "jpg", "jpeg", "webp", "gif",
                "pdf", "txt", "md", "csv",
                "doc", "docx", "ppt", "pptx",
                "xls", "xlsx"
            ],
            accept_multiple_files=True,
            key="file_uploader_save"
        )

        st.markdown("**Auto-expire**")
        fexp_choice = st.selectbox(
            "Choose expiry window",
            ["Off", "10 minutes", "1 hour", "24 hours", "Custom..."],
            index=0,
            key="file_exp_choice"
        )
        fcustom_mins = None
        if fexp_choice == "Custom...":
            fcustom_mins = st.number_input("Custom expiry (minutes)", min_value=1, step=1, key="file_custom_minutes")

        destroy_files = st.checkbox("Destroy files after 1st successful read", key="file_destroy_checkbox")

        if st.button("📤 Upload to Code", type="primary", use_container_width=True, key="btn_files_upload"):
            if not code_fu or not pass_fu:
                st.warning("Please provide both **Code** and **Passphrase**.")
            elif not uploads:
                st.warning("Please select at least one file to upload.")
            else:
                file_records = []
                for f in uploads:
                    try:
                        data = f.getvalue()
                        file_records.append({
                            "name": f.name,
                            "data": data,
                            "mime": f.type or "application/octet-stream",
                            "size": len(data),
                            "ts": now().isoformat(timespec="seconds")
                        })
                    except Exception as e:
                        st.warning(f"Could not read {getattr(f, 'name', 'file')}: {e}")

                expires_at = expiry_from_choice(fexp_choice, fcustom_mins)
                status = create_or_append_files(
                    code=code_fu,
                    passhash=sha256(pass_fu),
                    new_files=file_records,
                    expires_at=expires_at,
                    destroy_on_read=destroy_files
                )
                if status == "auth_failed":
                    st.error("Authentication failed. Code exists but passphrase is incorrect.")
                elif status == "created":
                    st.success(f"✅ Created new file entry for this Code. Added {len(file_records)} file(s).")
                else:
                    st.success(f"✅ Appended {len(file_records)} file(s) to this Code.")

    with col_get:
        st.subheader("Access / Download Files")
        code_fg = st.text_input("Code", key="file_code_fetch")
        pass_fg = st.text_input("Passphrase", type="password", key="file_pass_fetch")
        if st.button("🔓 Fetch Files", use_container_width=True, key="btn_files_fetch"):
            if not code_fg or not pass_fg:
                st.warning("Please provide both **Code** and **Passphrase**.")
            else:
                if not check_auth(code_fg, pass_fg):
                    st.error("Invalid Code or Passphrase.")
                else:
                    entry = get_entry(code_fg)
                    # Expiry check & prune
                    status, msg = prune_if_expired(entry, "files")
                    if status == "expired":
                        st.info(msg)

                    files = entry["files"]["items"]
                    if not files:
                        st.info("No files saved for this Code yet.")
                    else:
                        st.success(f"✅ Retrieved {len(files)} file(s).")
                        bundle = make_zip(files)
                        st.download_button(
                            "⬇️ Download ALL as ZIP",
                            data=bundle,
                            file_name=f"notebridge_{code_fg}_{now().strftime('%Y%m%d_%H%M%S')}.zip",
                            mime="application/zip",
                            use_container_width=True,
                        )

                        imgs = [f for f in files if is_image_mime(f["mime"])]
                        others = [f for f in files if not is_image_mime(f["mime"])]

                        if imgs:
                            st.markdown("### Images")
                            grid = st.columns(3)
                            for i, item in enumerate(imgs):
                                with grid[i % 3]:
                                    try:
                                        img = Image.open(io.BytesIO(item["data"]))
                                        st.image(img, caption=f"{item['name']} • {human_size(item['size'])}", use_container_width=True)
                                    except Exception:
                                        st.warning(f"Preview failed for {item['name']} (download below).")
                                    st.download_button(
                                        "⬇️ Download",
                                        data=item["data"],
                                        file_name=item["name"],
                                        mime=item["mime"],
                                        key=f"dl_img_{i}",
                                        use_container_width=True
                                    )

                        if others:
                            st.markdown("### Other Files")
                            for j, item in enumerate(others):
                                with st.container(border=True):
                                    st.write(f"**{item['name']}**  \n{item['mime']} • {human_size(item['size'])} • {item['ts']}")
                                    st.download_button(
                                        "⬇️ Download",
                                        data=item["data"],
                                        file_name=item["name"],
                                        mime=item["mime"],
                                        key=f"dl_file_{j}",
                                    )

                        if entry["files"]["destroy_on_read"]:
                            destroy_after_read(entry, "files")
                            st.warning("☠️ One-time read: files have been destroyed after this fetch.")

st.markdown("---")
# Distinctive creator footer
st.markdown(
    """
    <div style="text-align:center;opacity:0.7;padding:8px 0 0 0;">
      <span style="font-size:12px;letter-spacing:0.08em;">⌁ Crafted for clinicians • <b>NoteBridge</b> ⌁</span><br/>
      <span style="font-size:12px;">Created by <span style="font-variant:small-caps;">Rabindra Subedi</span> ✍️</span>
    </div>
    """,
    unsafe_allow_html=True
)
st.caption(
    "Tip: Run `streamlit run app.py` and open the **Network URL** on both devices. "
    "Use the same **Code + Passphrase** to save/fetch."
)
