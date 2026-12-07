'use client';
import { useApi } from './hooks';

/** Parâmetros liga/desliga públicos (menu Parâmetros do painel). O servidor também bloqueia; a interface só esconde. */
export type Features = {
  ps5_psn_enabled?: boolean; psapp_link_enabled?: boolean;
  sales_paused: boolean; sales_paused_reason: string; signup_enabled: boolean; google_login_enabled: boolean;
  queue_mode_enabled: boolean; scheduled_mode_enabled: boolean; coupons_enabled: boolean; keyboard_mouse_enabled: boolean;
  controls_menu_enabled: boolean;
  public_streams_enabled: boolean; support_tickets_enabled: boolean; support_attachments_enabled?: boolean; share_button_enabled: boolean; card_payments_enabled?: boolean; disabled_platforms: string[];
  game_image_rights_enabled?: boolean; catalog_ratings_enabled?: boolean; instagram_handle?: string; owner_share_bps?: number; support_hours_text?: string;
  min_download_mbps?: number; max_rtt_ms?: number; max_jitter_ms?: number; max_packet_loss_pct?: number;
};

export function useFeatures(): Features | null {
  return useApi<Features>('/features', 60000).data;
}
