# Holdout offline de contexto Python

O manifesto v1 fixa dez funções de Click, Requests, ItsDangerous e packaging, com os spans e nomes dos dois ensaios públicos. Os quatro primeiros casos verificam o corpo. A segunda coorte também verifica os imports diretos no modo com módulo. Em ambos os modos a contagem usa os bytes UTF-8 das linhas selecionadas com os terminadores originais. Os dois casos com imports sob `TYPE_CHECKING` têm uma métrica complementar, fora do código de saída principal.

Copie `verificar_holdout_python.py` e `holdout_python.json` juntos para uma área de controle e registre os SHA-256 dos dois antes de executar a referência ou a candidata. Mantenha essa área e os clones protegidos contra escrita pelo processo da candidata. Execute sem rede e sem segredos. Prepare cada pacote a partir do SHA avaliado e passe em `--package` o diretório que contém `anaconda_harness`, usando a mesma versão de Python em ambos os braços.

Com os quatro clones locais já providos e os commits do manifesto disponíveis, rode na área de controle:

```text
python -I -B verificar_holdout_python.py --package /copia/da/revisao --clone pallets/click=/clones/click --clone psf/requests=/clones/requests --clone pallets/itsdangerous=/clones/itsdangerous --clone pypa/packaging=/clones/packaging
```

O verificador lê os objetos Git locais, confere o commit, o blob e o SHA-256 e passa os textos ao analisador do ANACONDA. O subconjunto de Git usado é somente leitura e não consulta remotos. Os quatro projetos são dados de entrada. A saída JSON inclui o hash do manifesto, contagens por métrica e resultados por caso e modo. O retorno é `0` quando os critérios principais conferem, `1` quando há desacordo e `2` quando falta um pré-requisito ou falha a integridade dos dados.

## Divergência observada em `base64_decode`

Em `9c4716f4` e `335ed8ad`, o verificador retornou `1` com o mesmo resultado nas 16 observações. As métricas de nomes e bytes acertaram 16/16, a de linhas exatas acertou 15/16 e as anotações sob `TYPE_CHECKING` acertaram 2/2. No modo com módulo, a seleção de `pallets/itsdangerous:base64_decode` contém todas as linhas exigidas e também as linhas 11 a 17 de `want_bytes`, função local chamada pelo alvo. O trecho ocupa 620 dos 700 bytes disponíveis. O manifesto v1 exige a seleção exata e continua sinalizando essas linhas adicionais.
