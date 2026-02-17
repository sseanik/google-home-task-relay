const path = require('path');
const webpack = require('webpack');

// Load environment variables from .env file in pi directory
require('dotenv').config({ path: path.resolve(__dirname, '../pi/.env') });

// Validate required environment variables at build time
const PI_HOST = process.env.LOCAL_HOME_PI_HOST || process.env.PI_HOST;
const PI_TOKEN = process.env.LOCAL_HOME_PI_TOKEN || process.env.PI_TOKEN;

if (!PI_HOST) {
  console.error('\n❌ ERROR: LOCAL_HOME_PI_HOST or PI_HOST must be set in .env file');
  console.error('   Example: LOCAL_HOME_PI_HOST=192.168.1.100\n');
  process.exit(1);
}

if (!PI_TOKEN) {
  console.error('\n❌ ERROR: LOCAL_HOME_PI_TOKEN or PI_TOKEN must be set in .env file');
  console.error('   Example: PI_TOKEN=your-secret-token\n');
  process.exit(1);
}

// Debug mode - set to 'true' for verbose logging, 'false' for production
const DEBUG_MODE = process.env.LOCAL_HOME_DEBUG || 'false';

console.log(`✓ Building with PI_HOST=${PI_HOST}`);
console.log(`✓ Building with PI_TOKEN=***${PI_TOKEN.slice(-4)}`);
console.log(`✓ Building with DEBUG_MODE=${DEBUG_MODE}`);

module.exports = {
  entry: './src/index.ts',
  output: {
    filename: 'bundle.js',
    path: path.resolve(__dirname, 'dist'),
    library: {
      type: 'umd',
      name: 'TaskRelayLocalHome'
    },
    globalObject: 'this'
  },
  resolve: {
    extensions: ['.ts', '.js']
  },
  module: {
    rules: [
      {
        test: /\.ts$/,
        use: 'ts-loader',
        exclude: /node_modules/
      }
    ]
  },
  plugins: [
    // Inject environment variables at build time
    new webpack.DefinePlugin({
      'process.env.PI_HOST': JSON.stringify(PI_HOST),
      'process.env.PI_TOKEN': JSON.stringify(PI_TOKEN),
      'process.env.PI_PORT': JSON.stringify(process.env.LOCAL_HOME_PI_PORT || '5000'),
      'process.env.DEBUG_MODE': JSON.stringify(DEBUG_MODE)
    })
  ],
  target: 'web',
  mode: 'production',
  optimization: {
    minimize: true
  }
};
