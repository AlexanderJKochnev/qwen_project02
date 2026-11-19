// src/types/base.ts

export interface BaseModel {
  id: number;
}

export interface LangFields {
  name?: string;
  name_ru?: string;
  name_fr?: string;
  description?: string;
  description_ru?: string;
  description_fr?: string;
}

export interface TimestampFields {
  created_at?: string;
  updated_at?: string;
}

export interface ReadSchema extends BaseModel, LangFields {}
export interface CreateSchema extends LangFields {
  name: string;
}
export interface UpdateSchema extends Partial<LangFields> {
  name?: string;
}

/** Простой список (без пагинации) — это то, что возвращает /all */
export type ListResponse<T> = T[];

/**
 * Пагинированный ответ.
 * Используется для offset-пагинации (search_smart_page).
 */
export interface PaginatedResponse<T> {
  items: T[];
  total_pages: number;
}

/** @deprecated keyset-пагинация больше не используется — оставлено для совместимости */
export interface Anchor {
  page_offset: number;
  last_score: string;
  last_id: number;
}