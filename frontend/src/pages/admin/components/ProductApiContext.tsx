import type { ReactNode } from 'react';
import { ProductContext, type Product } from './productApi';

export function ProductApiProvider({ product, children }: { product: Product; children: ReactNode }) {
  return <ProductContext.Provider value={product}>{children}</ProductContext.Provider>;
}
