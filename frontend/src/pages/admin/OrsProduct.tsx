import UspProduct from './UspProduct';
import { ProductApiProvider } from './components/ProductApiContext';

export default function OrsProduct() {
  return <ProductApiProvider product="ors"><UspProduct /></ProductApiProvider>;
}
