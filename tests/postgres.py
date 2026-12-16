import os

DSN = os.environ.get("AIOP_TEST_DATABASE_URL", "postgresql://aiop:aiop@127.0.0.1:5433/aiop")
