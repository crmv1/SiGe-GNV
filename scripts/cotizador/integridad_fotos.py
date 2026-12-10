"""Cache derivada por ruta/tamano/mtime; nunca contiene votos ni licencias."""
import hashlib,sqlite3
from pathlib import Path
from PIL import Image
class PhotoIntegrity:
    def __init__(self,root):
        self.db=sqlite3.connect(root/'integridad-fotos.sqlite',timeout=30,isolation_level=None)
        self.db.execute('CREATE TABLE IF NOT EXISTS fotos (path TEXT,size INTEGER,mtime INTEGER,sha TEXT,width INTEGER,height INTEGER,error TEXT,PRIMARY KEY(path,size,mtime))')
    def check(self,path):
        path=Path(path)
        try:st=path.stat()
        except OSError as e:return '',0,0,type(e).__name__
        key=(str(path),st.st_size,st.st_mtime_ns)
        found=self.db.execute('SELECT sha,width,height,error FROM fotos WHERE path=? AND size=? AND mtime=?',key).fetchone()
        if found:return found
        sha='';w=h=0;error=''
        try:
            with path.open('rb') as f:sha=hashlib.file_digest(f,'sha256').hexdigest()
            with Image.open(path) as image:w,h=image.size;image.verify()
        except (OSError,ValueError,Image.DecompressionBombError) as e:error=type(e).__name__
        self.db.execute('INSERT OR REPLACE INTO fotos VALUES(?,?,?,?,?,?,?)',(*key,sha,w,h,error))
        return sha,w,h,error
    def close(self):self.db.close()
