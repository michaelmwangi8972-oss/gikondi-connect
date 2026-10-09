import os

# On this laptop we always run in normal (non-production) mode,
# whatever the .env file says. Values set here win over .env.
os.environ["PRODUCTION"] = "0"

from app import app

if __name__ == "__main__":
    app.run(debug=True)