// Card 537: a página do jogo é montada no navegador e o HTML é igual para todos. Com a lista vazia, a Vercel
// gera cada endereço no primeiro acesso e passa a servi-lo pela CDN, como a home e o catálogo.
// Com a CSP por nonce ligada o HTML muda a cada pedido (o layout raiz lê os cabeçalhos): gerar estático ali
// resulta em erro 500, então a função deixa de existir e a página continua dinâmica.
export const generateStaticParams = process.env.CSP_REPORT_ONLY_NONCE === '1' ? undefined : () => [];

export default function GameLayout({ children }: { children: React.ReactNode }) {
  return children;
}
