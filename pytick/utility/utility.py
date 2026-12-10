import os
import sys
import httpx
from pydantic import BaseModel
from tenacity import asyncio
import yaml
import logging
import pandas as pd
import fcntl


def get_app_config() -> tuple[dict, list]:
    city = os.environ.get("TZ").split("/")[-1]
    app_config = read_config(file_path=os.environ.get("CONFIG_FILE"))
    app_config |= read_config(file_path=f"config_{city}.yaml")  
    tickers = []
    for k, v in app_config.get('indexes', {}).items():
        tickers.extend(v)
    tickers = list(set(tickers))
    tickers.sort()
    return app_config, tickers

def get_discord_token() -> str:
    city = os.environ.get("TZ").split("/")[-1].upper()
    token_env_var = f"DISCORD_BOT_TOKEN_{city}"
    return os.getenv(token_env_var, '')

def read_config(file_path):
    logger = get_logger('utility', logging.DEBUG)
    try:
        with open(file_path, "r") as f:
            return yaml.safe_load(f)
    except Exception as e:
        logger.warning(f"Exception reading config file {file_path}: {e}")
        return {}


def read_file(file_path):
    logger = get_logger('utility', logging.DEBUG)
    try:
        with open(file_path, "r") as f:
            return f.read()
    except Exception as e:
        logger.warning(f"Exception reading file {file_path}: {e}")
        return ""


def save_config(key: str, data: dict, path: str):
    # Save the dictionary to a YAML file
    to_write = read_config(path)
    with open(path, "w") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        if key is None:
            to_write = data
        else:
            to_write[key] = data
        yaml.dump(to_write, file, default_style='"')
        fcntl.flock(file, fcntl.LOCK_UN)


def get_logger(name: str, level: int = logging.INFO) -> logging.Logger:
    """
    Get a logger configured to log to the console.

    :param name: The name of the logger, usually `__name__`.
    :param level: The logging level (default is INFO).
    :return: Configured Logger instance.
    """
    logger = logging.getLogger(name)
    if not logger.hasHandlers():
        logger.setLevel(level)

        console_handler = logging.StreamHandler()
        console_handler.setLevel(level)
        console_handler.setStream(sys.stdout)
        formatter = logging.Formatter(
            '%(asctime)s - %(name)s:%(lineno)d - %(levelname)s - %(message)s')
        console_handler.setFormatter(formatter)

        logger.addHandler(console_handler)

    return logger


def normalize_index_to_tz(df, tz_str):
    """
    Normalize DataFrame index to tz-aware with the given timezone.
    Handles both tz-naive and tz-aware indices.
    Assumes naive datetimes are already in the target timezone.
    """
    df.index = pd.to_datetime(df.index, errors='coerce')
    if getattr(df.index, 'tz', None) is None:
        # Assume naive datetimes are already in the target timezone
        df.index = df.index.tz_localize(tz_str)
    else:
        # Convert from existing timezone to target timezone
        df.index = df.index.tz_convert(tz_str)
    return df


def clean_gherkin(gherkin: str) -> str:
    """
    Clean Gherkin string by removing extra whitespace and newlines.
    """
    # Remove leading/trailing whitespace and newlines
    ret = gherkin.strip(' \r\n').strip("```")

    lines = []
    for line in ret.splitlines():
        # Strip leading/trailing whitespace from each line
        line = line.strip()
        if line:
            lines.append(line)
    # Join non-empty lines with a single newline
    return '\n'.join(lines)


class RetVal(BaseModel):
    status: bool = False
    message: str
    errors: list[str] = []
    data: dict = {}

async def request_server(port, endpoint: str, data: dict, timeout=1*60*60, method='POST'):
    # Direct container-localhost call to the app; auth is enforced by
    # Caddy at the public entrypoint, so no API key is sent here.
    async with httpx.AsyncClient() as client:
        try:
            # If this task is cancelled (e.g. by the UI), 
            # httpx will drop the connection immediately.
            base_url = f"http://localhost:{port}"
            if method == 'POST':
                r = await client.post(
                    f"{base_url}/{endpoint}", 
                    json=data, 
                    timeout=timeout
                )
            elif method == 'GET':
                r = await client.get(
                    f"{base_url}/{endpoint}", 
                    params=data, 
                    timeout=timeout
                )
            return r
        except asyncio.CancelledError:
            print("Request was cancelled by the client-side logic.")
            raise

if __name__ == "__main__":
    # Example usage of the utility functions
    config, tickers = get_app_config()
    print("Loaded configuration:", config)
    print("Tickers:", tickers)