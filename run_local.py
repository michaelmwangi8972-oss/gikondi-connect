import os

# On this laptop we always run in normal (non-production) mode,
# whatever the .env file says.
os.environ["PRODUCTION"] = "0"

from entry import application as app

if __name__ == "__main__":
    app.run(debug=True)
