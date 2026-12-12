// Live channel data (/api/data), same code as on Vercel
exports.handler = require("./_adapter")(require("../../api/data.js"));
