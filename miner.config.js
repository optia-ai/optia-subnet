// PM2: pm2 start miner.config.js   (edit WALLET / HOTKEY first; keys go in .env)
module.exports = {
  apps: [{
    name: "sn47-miner",
    script: ".venv/bin/sn47",
    args: "miner start --wallet WALLET --hotkey default --port 8091",
    interpreter: "none",
    autorestart: true,
    max_restarts: 50,
    restart_delay: 5000,
  }],
};
