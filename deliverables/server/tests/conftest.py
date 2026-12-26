import os
import tempfile

# Antes de importar la app: nada de pruebas en la base de datos ni en los registros reales
_tmp = tempfile.mkdtemp(prefix="nequipos_tests_")
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_tmp, "test.db").replace("\\", "/")
os.environ["LOG_DIR"] = os.path.join(_tmp, "logs")
os.environ["AUDIO_DIR"] = os.path.join(_tmp, "audio")
os.environ["JWT_SECRET_KEY"] = "clave-exclusiva-de-las-pruebas-0123456789abcdef"
