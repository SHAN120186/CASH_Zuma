// Товары, выбранные в расход или пересчёт: их серии с остатками и введённое по сериям количество.
import {ref, watch, onMounted} from 'vue';

export function useChosen(props, read) {
  const chosen = ref([]);
  const card = id => read(`/api/stock/products/${id}`);
  async function add(item) {
    const product = await card(item.id);
    if (product && !chosen.value.some(x => x.product.id === product.id)) chosen.value.push({product, rows: {}, total: ''});
  }
  // Кнопка обновления перечитывает остатки, а введённое количество остаётся.
  async function reload() {
    for (const x of chosen.value) {
      const product = await card(x.product.id);
      if (!product) return;
      x.product = product;
    }
  }
  watch(() => props.refresh, reload);
  // Пока сотрудник входил заново, остатки могли измениться.
  onMounted(() => props.restored && reload());
  if (props.product) add(props.product);
  return {chosen, add};
}
