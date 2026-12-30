import type { Metadata } from 'next';

export const metadata: Metadata = {
  title: 'Quero ser parceiro streamer',
  description: 'Candidate-se à parceria de streamer do Time de Fora: cupom próprio e comissão sobre as vendas.',
};

export default function Layout({ children }: { children: React.ReactNode }) {
  return children;
}
