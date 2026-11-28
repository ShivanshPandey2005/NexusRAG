import os, sys, tempfile
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(tempfile.mkdtemp(), "t.db")
os.environ["REDIS_URL"] = "redis://127.0.0.1:1/0"
os.environ["OPENAI_API_KEY"] = ""
os.environ["AUTH_SECRET"] = "test-secret"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
