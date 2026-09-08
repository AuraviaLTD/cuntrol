"""Mint a two-minute, single-use localhost launch link without exposing the access key."""
import argparse
import json
import os
import secrets
import time
from pathlib import Path


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--state',type=Path,required=True)
    parser.add_argument('--port',type=int,default=18882)
    args=parser.parse_args()
    args.state.mkdir(mode=0o700,parents=True,exist_ok=True)
    nonce=secrets.token_urlsafe(32)
    target=args.state/'launch.json'
    fd=os.open(target,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
    with os.fdopen(fd,'w') as f:json.dump({'nonce':nonce,'at':time.time()},f)
    print(f'http://127.0.0.1:{args.port}/launch/{nonce}')


if __name__=='__main__':main()
