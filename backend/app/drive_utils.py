import re
import httpx
from fastapi import HTTPException
from .config import get_settings

async def extract_folder_links(folder_url: str) -> list[str]:
    """Given a Google Drive folder URL, list all files inside and return their direct download links."""
    # Match folder ID from URL
    # https://drive.google.com/drive/folders/1234567890abcdef?usp=sharing
    m = re.search(r"/folders/([A-Za-z0-9_-]+)", folder_url)
    if not m:
        m = re.search(r"id=([A-Za-z0-9_-]+)", folder_url)
    if not m:
        return [folder_url]  # Not a recognizable folder link
        
    folder_id = m.group(1)
    api_key = get_settings().google_drive_api_key
    if not api_key:
        raise HTTPException(
            status_code=500,
            detail="GOOGLE_DRIVE_API_KEY is not set in backend environment."
        )

    # Call Google Drive API v3
    url = "https://www.googleapis.com/drive/v3/files"
    params = {
        "q": f"'{folder_id}' in parents and trashed = false",
        "fields": "files(id, name, mimeType)",
        "key": api_key
    }
    
    async with httpx.AsyncClient() as client:
        resp = await client.get(url, params=params)
        if resp.status_code != 200:
            raise HTTPException(
                status_code=502,
                detail=f"Failed to read Google Drive folder. Ensure it is set to 'Anyone with the link'. Status: {resp.status_code}"
            )
            
        data = resp.json()
        files = data.get("files", [])
        
        # Sort files by name so order is predictable
        files.sort(key=lambda f: f.get("name", ""))
        
        links = []
        for f in files:
            # We only want media files (images or videos)
            mime = f.get("mimeType", "")
            if mime.startswith("image/") or mime.startswith("video/"):
                file_id = f["id"]
                links.append(f"https://www.googleapis.com/drive/v3/files/{file_id}?alt=media&key={api_key}")
                
        return links
