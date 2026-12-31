import type { MetadataRoute } from 'next';

const BASE_URL = 'https://timedefora.com.br';

export default function sitemap(): MetadataRoute.Sitemap {
  return [
    { url: `${BASE_URL}/`, changeFrequency: 'daily', priority: 1 },
    { url: `${BASE_URL}/jogos`, changeFrequency: 'daily', priority: 0.9 },
    { url: `${BASE_URL}/como-funciona`, changeFrequency: 'monthly', priority: 0.8 },
    { url: `${BASE_URL}/alugue-seu-console`, changeFrequency: 'monthly', priority: 0.8 },
    { url: `${BASE_URL}/parceiro-streamer`, changeFrequency: 'monthly', priority: 0.5 },
    { url: `${BASE_URL}/suporte`, changeFrequency: 'monthly', priority: 0.6 },
    { url: `${BASE_URL}/termos`, changeFrequency: 'yearly', priority: 0.3 },
    { url: `${BASE_URL}/privacidade`, changeFrequency: 'yearly', priority: 0.3 },
    { url: `${BASE_URL}/politica-cancelamento`, changeFrequency: 'yearly', priority: 0.3 },
    { url: `${BASE_URL}/historico-termos`, changeFrequency: 'yearly', priority: 0.2 },
  ];
}
