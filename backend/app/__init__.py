"""GovMatch backend."""
from dotenv import load_dotenv

# Settings are read from the environment when the modules below are imported, so
# backend/.env (if there is one) is loaded here, before any of them. Variables that
# are already set win over the file.
load_dotenv()
