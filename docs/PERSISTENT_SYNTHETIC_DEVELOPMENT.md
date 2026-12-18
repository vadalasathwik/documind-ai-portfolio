# Isolated synthetic development

The macOS lifecycle helper uses a separate `DocuMindAIPortfolio` directory under the user's Application Support directory, and the `com.documind.ai.portfolio.synthetic-development.database` Keychain service. It requires PostgreSQL 17 with pgvector. Set `DOCUMIND_PG_BIN` to the directory containing pg_ctl, initdb and psql if the Homebrew default differs. It uses ports 3127, 8127 and 55460. Ollama must be running separately on loopback port 11434.

After installing the Python virtual environment and frontend dependencies as described in the README, run `bash scripts/manage_persistent_synthetic_dev.sh init` once on a fresh destination. Start the backend with `bash scripts/manage_persistent_synthetic_dev.sh run-backend review` and the frontend with `bash scripts/manage_persistent_synthetic_dev.sh run-frontend` in separate terminals. Use `status` to inspect and `stop` to stop the owned services. The verification backend uses a separate database via `run-backend verify`. Never reuse personal data or put database passwords in shell history. Medical is synthetic-only.

## Fresh setup only

The lifecycle helper requires its owner-only directory tree to exist. On a machine with no existing portfolio runtime, create it explicitly before initialization. Stop if the destination already exists.

```bash
root="$HOME/Library/Application Support/DocuMindAIPortfolio"
if [ -e "$root" ] || [ -L "$root" ]; then
  echo "Portfolio runtime already exists; inspect it before proceeding."
else
  (umask 077; mkdir -p "$root/synthetic-development/"{runtime,postgres,logs,process})
fi
```

Run the initialization command only after confirming this is the new portfolio directory. The helper requires macOS Keychain, PostgreSQL 17 with pgvector, Swift, and the local Ollama models. The default PostgreSQL binary directory can be overridden with `DOCUMIND_PG_BIN`.
