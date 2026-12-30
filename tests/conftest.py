import sys
from pathlib import Path

# Permite `import rerdeploy` a partir de scripts/.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
