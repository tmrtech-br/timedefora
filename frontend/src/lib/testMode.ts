export const TEST_MODE_KEY = 'tdf-test-mode';
export const TEST_MODE_CLASS = 'test-mode-on';

/** Roda no <head>, antes da pintura: reserva o espaço da faixa só para quem já viu o modo de teste. */
export const TEST_MODE_SCRIPT = `try{if(localStorage.getItem('${TEST_MODE_KEY}')==='1')document.documentElement.classList.add('${TEST_MODE_CLASS}')}catch(e){}`;
