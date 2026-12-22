import { run } from './monitor.mjs';

export default {
  async scheduled(controller, env) {
    const events = await run(env);
    console.log(JSON.stringify({ cron: controller.cron, events }));
  },
};
