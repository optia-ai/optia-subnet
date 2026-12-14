// PM2: pm2 start validator.config.js   (first run: add --no-weights, then --dry-run, then remove both)
module.exports = {
  apps: [{
    name: "sn47-validator",
    script: ".venv/bin/sn47",
    args: "validator start --wallet WALLET --hotkey default --state-dir state --no-weights",
    interpreter: "none",
    autorestart: true,
    max_restarts: 50,
    restart_delay: 10000,
  }],
};
