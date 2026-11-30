import os, sys, uvicorn
os.chdir(r"c:\Users\ghans\Downloads\sop-agent-main\sop-agent-main")
sys.path.insert(0, r"c:\Users\ghans\Downloads\sop-agent-main\sop-agent-main")
from server.main import create_app
app = create_app()
uvicorn.run(app, host="127.0.0.1", port=8000, log_level="info")
