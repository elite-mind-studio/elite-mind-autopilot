// Owner thumbnail upload (/api/thumb), same code as on Vercel
exports.handler = require("./_adapter")(require("../../api/thumb.js"));
