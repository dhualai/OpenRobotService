import { createContext, useContext } from 'react';
import * as usp from '@/api/usp';
import { orsProductApi } from '@/api/ors';

export type Product = 'usp' | 'ors';
export const ProductContext = createContext<Product>('usp');

export function useProductApi() {
  const product = useContext(ProductContext);
  return { product, productName: product.toUpperCase(), api: product === 'ors' ? orsProductApi : usp };
}

export function knowledgeReleaseProduct(path: string): Product {
  const parts = path.replace(/\\/g, '/').split('/');
  return ['team', '团队知识'].includes(parts[0]) && parts[1]?.toLowerCase() === 'ors' ? 'ors' : 'usp';
}
