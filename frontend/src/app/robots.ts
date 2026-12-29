import type { MetadataRoute } from 'next';

export default function robots(): MetadataRoute.Robots {
  return {
    rules: {
      userAgent: '*',
      allow: '/',
      disallow: [
        '/admin',
        '/api',
        '/cadastrar',
        '/checkout',
        '/configuracoes',
        '/conta',
        '/controles',
        '/entrar',
        '/favoritos',
        '/jogar',
        '/mfa',
        '/minhas-filas',
        '/notificacoes',
        '/pagamentos',
        '/perfil',
        '/proprietario',
        '/recebimentos',
        '/recuperar-senha',
        '/redefinir-senha',
        '/sessoes',
        '/streamer',
        '/verificar-email',
      ],
    },
    sitemap: 'https://timedefora.com.br/sitemap.xml',
  };
}
