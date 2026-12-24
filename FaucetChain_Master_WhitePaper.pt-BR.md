# FaucetChain

**Microdistribuição com liquidação na Solana.**

Versão 2.2 · revisada em 9 de novembro de 2026 · substitui a versão 2.1 de 7 de outubro de 2026

Tradução de [`FaucetChain_Master_WhitePaper.md`](FaucetChain_Master_WhitePaper.md).
Onde as duas divergirem, a versão em inglês é a referência.

**Resumo.** Uma torneira paga valores pequenos demais para carregar uma taxa de
transação, então as plataformas de torneiras guardam os saldos num livro privado
e pagam quando o operador decide, e nada nessa promessa pode ser conferido.
Propomos separar a distribuição da custódia. Os claims são registrados numa
appchain, onde uma ação não custa nada e é cadenciada por uma prova de trabalho
calculada no navegador e por uma cota horária fixa. O dinheiro fica na Solana,
num cofre cuja autoridade é a própria campanha. Periodicamente, o que os
usuários ganharam é reduzido a uma árvore de Merkle e só a raiz, de 32 bytes, é
publicada; o programa recusa uma raiz que o cofre não cobre, e paga cada folha
uma única vez, à chave a partir da qual ela foi calculada. O usuário saca com
uma prova de inclusão e um relayer paga a taxa, de modo que ninguém precisa ter
SOL para receber. Uma torneira Web2 que já existe entra com uma chamada HTTP
feita depois do próprio pagamento, e continua funcionando se esta rede estiver
fora do ar. O sistema roda na devnet da Solana com tokens de teste, e este
documento separa o que está construído do que está apenas projetado.

> **Situação.** Tudo o que está descrito aqui roda na **devnet** da Solana, com
> tokens de teste. Nada neste documento está listado, à venda ou é resgatável
> por dinheiro, e a seção 17 diz o que este documento não é.

---

## 1. Introdução

Torneiras pagam quantias minúsculas por pequenas ações. A conta só fecha se cada
pagamento custar quase nada, e é por isso que toda grande plataforma de
torneiras acaba virando um livro-caixa privado: um saldo interno que dizem que
você tem, pago quando e se o operador decidir.

Esse arranjo tem um modo de falha, e é o único que importa. Uma pessoa pode
ganhar por semanas e descobrir, na hora do saque, que o dinheiro nunca esteve
lá. Nenhuma disponibilidade e nenhuma boa intenção resolvem isso, porque nada
na promessa jamais pôde ser conferido.

A FaucetChain divide o problema em dois.

| | A appchain | O programa na Solana |
| --- | --- | --- |
| Cuida de | milhares de claims minúsculos por hora | custódia do orçamento e de cada pagamento |
| Custo por ação | nenhum | uma transação, paga por um relayer |
| Pode errar sobre | quem ganhou o quê | nada para o qual não tenha recebido uma prova |

A distribuição continua rápida e gratuita onde precisa ser. A custódia vai para
uma cadeia pública [4] onde qualquer um confere. A única coisa que atravessa de um
lado para o outro é uma raiz de Merkle de 32 bytes.

![As duas camadas e a raiz que atravessa de uma para a outra](public/whitepaper/fig1-layers.pt-BR.svg)

*Figura 1. A distribuição acontece na appchain e a custódia fica na Solana. Só a
raiz atravessa.*

Os fundos do parceiro nunca passam por uma ponte. Entram num cofre de campanha
na Solana e saem dele para os usuários. Não há ativo embrulhado, não há
custodiante no meio, e não há mensagem que emita alguma coisa se for forjada.

---

## 2. Proof of Claim

Os blocos não são minerados queimando eletricidade nem pelo maior stake. São
produzidos pela distribuição acontecendo de fato.

Um claim exige que o navegador resolva um pequeno quebra-cabeça keccak antes de
o servidor registrá-lo, a ideia que o Hashcash aplicou ao e-mail [3]. Isso faz três coisas: custa uma fração real de segundo
por claim, faz a coleta automatizada custar o mesmo que o uso humano, e amarra a
produção de blocos àquilo que a rede existe para fazer.

A dificuldade não é fixa. Ela sobe conforme a cota horária é consumida, de modo
que os claims mais baratos da hora ficam com quem chega primeiro e os últimos
custam mais trabalho. Um segundo limite restringe quantas carteiras distintas um
mesmo endereço IP pode atender por hora.

Nenhum dos dois é um desestímulo teórico. Ambos são aplicados em código e
cobertos por testes que falham se o limite deixar de funcionar.

---

## 3. A cota horária

A rede libera no máximo **2.000 $CLAIM por hora**, somando todas as torneiras
conectadas a ela. Quando a cota se esgota, os claims pausam até a hora seguinte.

O objetivo é controle de inflação e resistência a bots: um teto rígido significa
que uma botnet não consegue drenar a emissão de um dia em dez minutos, e faz o
custo de atacar a rede crescer com o tempo, não com o hardware.

As outras duas coisas que emitem $CLAIM seguem a mesma regra: um pool fixo,
dividido entre quem participa, nunca uma taxa. Os nós que ficam online dividem
**1.695 $CLAIM por época de uma hora**, ponderados pelo tempo no ar. O $CLAIM
travado na appchain divide **200 $CLAIM por hora**, ponderado pelo depósito e
pela faixa de prazo. Travar mais não emite mais; dilui os outros. Cada pagamento
é limitado pelo que resta do pool, da hora e do supply.

A versão anterior deste documento descrevia a pausa como uma forma de fabricar
escassez e urgência nos usuários. Era um motivo ruim e foi abandonado. O limite
existe para tornar a emissão previsível e a rede cara de explorar, não para
pressionar ninguém a clicar mais rápido.

---

## 4. $CLAIM

- **Supply fixo: 99.000.000.** Nenhum mecanismo emite além disso.
- **Sem gás para o usuário.** Fazer claim e receber não custam nada na
  appchain. Sacar para a Solana custa uma taxa de transação, e um relayer paga —
  quem tem zero SOL ainda consegue receber.
- **Queima é opcional.** Nenhuma taxa é destruída automaticamente. Deflação por
  decreto encolhe o volume de que uma rede de distribuição depende, então
  qualquer queima é um ato deliberado, não um efeito colateral de usar o
  sistema.
- **É um token de testnet.** O $CLAIM vive no livro da appchain. Não está
  listado em lugar nenhum, não pode ser vendido e não é dinheiro.

### O que não está decidido

Duas coisas que o leitor espera encontrar nesta seção estão ausentes porque não
foram decididas, e um número escrito aqui seria lido como compromisso.

**Alocação.** O teto é fixo; como ele se divide entre comunidade, tesouraria,
equipe e liquidez, não. Um gráfico de 30/30/20/20 já apareceu na página de
Tokenomics do produto. Nenhum documento o sustenta, ele nunca foi adotado como
política e não compromete ninguém até que este documento diga o contrário. Não
há cronograma de vesting porque não há alocação a liberar. A distribuição de
gênese é especificação, não comportamento.

**Emissão depois do teto.** Não há halving nem decaimento. Com os pools
constantes de hoje, o teto seria atingido em cerca de sete anos, e nesse dia a
emissão simplesmente para. Há duas respostas na mesa: um decaimento no teto
horário, para a emissão diminuir aos poucos em vez de parar, ou o rendimento da
tesouraria (seção 8) assumindo conforme a emissão cai. A segunda combina com o
que já está construído. Nenhuma foi escolhida, e escolher é condição para a
mainnet, não algo para depois dela.

---

## 5. Liquidação na Solana

Esta é a parte que transforma uma promessa em algo conferível.

**Uma campanha** é aberta por um parceiro que quer distribuir tokens. Ela
registra o patrocinador, o operador autorizado a publicar raízes, o mint e os
totais correntes. Seu cofre é uma conta de token cuja autoridade é a própria
campanha — não uma chave que alguém guarda. Campanhas aceitam apenas mints SPL
clássicos; o programa recusa qualquer outro na criação da campanha, e a appchain
recusa registrar uma campanha cujo mint a cadeia não conhece.

**O financiamento** move os tokens do parceiro para esse cofre. A partir desse
momento, o que a campanha deve e o que ela tem são ambos públicos.

**Um clique consome o orçamento.** Cada claim numa torneira inscrita retira da
campanha a uma taxa que a rede calcula a partir do orçamento que resta no mês e
de quantas pessoas o dividem. **80% de cada gota é do usuário e 20% é da
tesouraria.**

**Um lote** fecha periodicamente. Toda recompensa ganha desde o último lote por
um usuário que já vinculou uma carteira Solana entra numa única árvore de
Merkle [2], somada por destinatário, e só a raiz é publicada na cadeia. A parte
acumulada da tesouraria entra na mesma árvore como uma folha própria.

![Uma árvore de Merkle de quatro folhas com a prova de inclusão de uma delas](public/whitepaper/fig2-merkle.pt-BR.svg)

*Figura 2. Um lote de quatro folhas. Para sacar a folha 2 o usuário apresenta os
dois irmãos sombreados; o programa recalcula o caminho e compara com a raiz
publicada, a mesma conferência que um cliente leve do Bitcoin faz para uma
transação [1].*

O 80/20 vale, portanto, por clique, não por lote. As recompensas de um usuário
esperam por uma carteira vinculada enquanto a parte da tesouraria se acumula por
campanha, então um lote pode ficar longe da proporção: o lote 22 é 76/24 e o
lote 24 é 49/51. Os dois estão corretos, e os dois podem ser lidos na cadeia.

**A prova de reserva é imposta, não declarada.** O programa recusa uma nova raiz
a menos que o cofre ainda cubra tudo o que já foi prometido mais tudo o que a
nova raiz acrescenta:

```
vault.amount >= committed - paid + total_amount
```

Um sequenciador que prometeu demais não consegue publicar. A verificação roda na
Solana, então não depende de o sequenciador ser honesto nem de estar no ar.

**Um saque** prova que uma folha pertence a uma raiz publicada. O programa não
aceita uma folha; ele a calcula a partir de quem assina, do valor e do índice,
de modo que uma chave só alcança a própria folha. É por isso que um usuário não
consegue tocar na parte da tesouraria no mesmo lote, e que o nosso próprio
backend também não consegue. Cada folha é dona de um bit no bitmap da sua raiz,
marcado no pagamento, então uma segunda tentativa falha na cadeia e não numa
consulta a banco de dados. Quem paga a taxa é um signatário separado do
destinatário, e é isso que permite ao relayer cobrir a taxa e o aluguel da
conta.

**Quanto custa um saque.** Medido, não estimado: na primeira vez que uma
carteira recebe um determinado token, o relayer paga 1.488.440 lamports de
aluguel da conta de token mais a taxa da transação, cerca de 1,5 milhão de
lamports no total. O aluguel é uma vez por pessoa por token; todo saque
posterior custa só a taxa. O subsídio, portanto, cresce com carteiras novas, não
com cliques, e é esse o número que o saque mínimo de uma campanha precisa
cobrir. A campanha define esse mínimo ao ser aberta.

**O que o operador não consegue fazer:** sacar de um cofre, pagar mais do que o
cofre cobre, pagar a mesma folha duas vezes, alterar uma raiz publicada ou
mexer numa campanha que não opera. O patrocinador também não consegue nada
disso, e não consegue retomar um token que já está dentro de uma raiz publicada.

Se o banco de dados da appchain se perder amanhã, cada raiz que já está na
Solana continua pagando exatamente o que prometeu, exatamente às carteiras para
as quais foi construída.

---

## 6. Como uma torneira Web2 se conecta

Uma torneira, do jeito que existe hoje, é um site com um banco de dados. Os
usuários entram com e-mail, os saldos são linhas de tabela, e ela paga por um
trilho que já escolheu, a FaucetPay ou uma transferência direta. Ela não tem
infraestrutura de carteira nem motivo para adquirir uma. Uma integração que
peça para mudar qualquer parte disso não será adotada, então esta pede uma única
chamada HTTP e mais nada.

**Três partes, dois bolsos.** Um *patrocinador* tem um token e quer colocá-lo em
muitas mãos. Uma *torneira* tem as mãos. Um *usuário* clica. A torneira continua
pagando a própria recompensa do próprio bolso, exatamente como antes; a
recompensa da campanha sai do cofre do patrocinador na Solana. São dívidas
separadas, de devedores separados, e uma tela que soma os dois números está
errada.

| | Pago de | Liquida em | Quem deve |
| --- | --- | --- | --- |
| A recompensa da própria torneira | a carteira da torneira | o trilho que ela já usa | a torneira |
| A recompensa da campanha | o cofre da campanha | a Solana, em lote | o patrocinador |

![O caminho de um clique, da torneira até a carteira do usuário](public/whitepaper/fig3-click.pt-BR.svg)

*Figura 3. O caminho de um clique. O pagamento da própria torneira acontece
antes de a FaucetChain ser chamada, e a chamada pode falhar.*

**Registrar.** O operador registra a torneira uma vez e recebe uma chave de API.
A chave é mostrada uma única vez e o servidor guarda só o SHA-256 dela, de modo
que ler o nosso banco de dados não entrega o direito de distribuir em nome de
uma torneira.

**Ser inscrita.** A campanha declara por quais torneiras quer pagar. A inscrição
é decisão da campanha, nunca da torneira: uma torneira não consegue se colocar
sozinha no orçamento de outra pessoa. Hoje quem registra isso é o operador da
rede, em nome do patrocinador.

**Uma chamada por claim.** Depois de gravar o próprio pagamento, o servidor da
torneira envia:

```
POST /api/faucethub/microclaim
X-Api-Key: fch_...

{ "user_wallet": "<endereço Solana do usuário>", "amount": 1.0 }
```

Duas regras não se negociam, e as duas tratam de quem depende do tempo no ar de
quem. A chamada é feita *depois* do commit da própria torneira, para que um
pagamento nunca espere por nós. E a falha dela é engolida: timeout curto, uma
linha de log, e o usuário recebe do mesmo jeito. A torneira piloto foi testada
apontando para um endereço morto; o claim foi creditado em 421 ms e respondeu
com o campo da FaucetChain vazio
([`integration/README.md`](integration/README.md)), e
`test_partner_survives_outage.py` mantém isso verdadeiro.

**A identidade é uma chave pública e mais nada.** A torneira envia o endereço
Solana do usuário. A conta na appchain é derivada dele, os últimos 20 bytes do
keccak256 da chave pública, e é creditada. Quando a mesma pessoa entrar depois
com a mesma carteira, cai exatamente nessa conta, com as recompensas já lá.
Nenhuma lista de usuários, nenhum e-mail e nenhuma etapa de vínculo de contas é
trocada, e a derivação é feita do nosso lado para que uma torneira em
hospedagem PHP compartilhada não precise nem de keccak nem de base58.

**A resposta diz o que aconteceu, inclusive quando não aconteceu nada.** Ela
lista cada campanha que pagou o clique e, à parte, cada campanha inscrita que
não pagou, com um motivo que um programa consegue tratar: sem orçamento ainda,
janela encerrada, orçamento gasto, cota do mês gasta, ou uma taxa que arredonda
para zero. Antes de essa segunda lista existir, uma campanha pequena demais para
expressar um clique não pagava ninguém, em silêncio. Cada item pago também vem
marcado como `vault` ou `deferred`: com lastro agora, ou um registro de trabalho
que o projeto liquidará na mainnet. Os dois não podem ser desenhados do mesmo
jeito.

**O que mais o clique faz.** A mesma chamada credita $CLAIM, o valor que a
torneira enviou, contra a caução da própria torneira. Desde 6 de novembro de
2026 o crédito é recusado se a caução não cobrir o que os usuários da torneira
ainda podem sacar mais o novo claim. Um usuário pode fazer um claim a cada cinco
minutos por torneira, e o `429` que impõe isso não é falha.

**O que a torneira mantém, e o que a chave dela não consegue fazer.** Ela mantém
os usuários, os pagamentos e a custódia do próprio dinheiro. A chave de API diz
qual torneira está chamando. Uma chave vazada consegue gastar a caução daquela
torneira em claims até ser trocada; não alcança o saldo de um usuário, porque
gastá-lo exige a assinatura desse usuário sobre a torneira, a carteira, o item e
o valor.

---

## 7. Quanto vale um clique

O patrocinador não define uma recompensa por clique. Ele define um orçamento, um
teto mensal e uma janela, e a rede transforma isso numa taxa que se move com o
número de pessoas que a dividem. Um orçamento despejado de uma vez premia quem
for mais rápido; um orçamento que goteja premia quem aparece.

Para cada campanha inscrita, a cada clique:

```
cota       = min(orçamento restante, teto mensal + sobra acumulada)
mês        = cota - gasto no mês
esperado   = max(usuários ativos, 30) x 288 x participação
bruto      = piso((mês / dias restantes no mês) / esperado)
usuário    = piso(bruto x 80 / 100)
tesouraria = bruto - usuário
```

*Usuários ativos* são as contas distintas que a campanha pagou nas últimas 24
horas. *288* é o máximo que uma pessoa consegue fazer num dia, a um claim a cada
cinco minutos. *Participação* é a fração desses claims possíveis que as pessoas
de fato fizeram no dia anterior, medida por campanha, com 0,10 presumido no
primeiro dia de uma campanha. Os valores são inteiros na menor unidade do token;
dinheiro nunca é float.

Três regras sustentam o desenho.

**O piso.** A taxa nunca é calculada contra menos de 30 usuários, por menos que
haja. Sem ele, uma torneira nova com cinco usuários entregaria a cada um deles
um quinto do mês, o que arruína o patrocinador e atrai quem vive de explorar
torneira vazia.

**A sobra acumula.** O que um mês não gasta é somado ao seguinte. Um orçamento
que expira empurra o operador a inflar cliques no último dia; um que acumula,
não.

**O teto é conferido quando a recompensa é creditada, não quando é paga.** O
programa recusa uma raiz que o cofre não cobre, e uma raiz recusada não paga
ninguém, inclusive todos os que clicaram honestamente. Por isso uma gota nunca
passa do que o mês ainda tem.

Um caso resolvido, com teto de 10.000 tokens por mês, mês de 30 dias e 10% de
participação. São os números presos pela autochecagem de
[`distribution.py`](distribution.py), que falha se o motor se afastar deles.

| Mês | Usuários | Disponível | Bruto por clique | O que decide |
| --- | --- | --- | --- | --- |
| 1 | 5 | 10.000 | 0,3858 | O piso de 30. Sobram cerca de 8.333, que passam adiante |
| 2 | 300 | 18.333 | 0,0707 | A contagem real, sobre um mês aumentado pela sobra |
| 3 | 1.000 | 10.000 | 0,0116 | A contagem real. Mais gente, gota menor |

**Entre o crédito e a carteira.** Uma recompensa creditada é uma linha na
appchain até um lote fechar (Figura 3). Só entram no lote as recompensas cujo
dono já vinculou uma carteira Solana; as outras esperam, e não se perdem. Numa
contagem, eram 48 de 86 pessoas que tinham ganhado tokens de campanha
([`skills/faucetchain/SKILL.md`](skills/faucetchain/SKILL.md)), e é por isso que
a torneira deve pedir a carteira antes do primeiro clique, não depois. Dentro do
lote, as recompensas são somadas por destinatário e ordenadas por endereço, a
parte acumulada da tesouraria entra como mais uma folha, e a raiz vai para a
Solana, onde a seção 5 assume. O mínimo de saque da campanha se aplica no fim.

**O que está errado nesses números, de propósito.** Os pisos estão baixos para
uma demonstração em devnet. Com eles, uma pessoa clicando 288 vezes numa
campanha que ninguém mais usa, com tráfego ralo o bastante para segurar a
participação no mínimo de 0,01, leva 2,67 vezes a cota de um dia inteiro. O
número está preso na mesma autochecagem para não poder se mexer sem aviso, e
subir os dois pisos é uma condição em [`BEFORE_MAINNET.md`](BEFORE_MAINNET.md).

---

## 8. Como a FaucetChain se sustenta

Uma torneira precisa de uma fonte de receita ou é uma contagem regressiva para a
insolvência. A maioria vende publicidade ou vende a atenção do usuário para
alguém pior.

A FaucetChain faz staking da própria tesouraria.

O capital da tesouraria é a parte de 20% de cada gota liquidada por uma
campanha, recolhida como uma folha igual à de qualquer um. Ela só ganha sobre
valor que foi de fato liquidado. A tesouraria faz staking desse capital em
protocolos de proof-of-stake, começando pelos acessíveis na Solana. O rendimento
é a receita da rede. Parte volta para a tesouraria para aumentar a base; parte
financia as recompensas que os usuários recebem.

Três coisas aqui são deliberadas:

**O capital é da empresa.** Os usuários não depositam e não têm posição nele.
Não podem perder nada, porque nunca tiveram nada em risco. O que eles usam é uma
torneira — fazem o claim e são pagos.

**O risco fica com quem o escolheu.** Staking traz risco de slashing e de preço.
Isso pertence à tesouraria que decidiu assumi-lo, não a quem veio buscar uma
fração de centavo.

**É receita, não promessa de retorno.** Nada aqui oferece ao usuário rendimento,
APY ou participação em coisa alguma. O rendimento financia um orçamento. O
orçamento financia recompensas. O usuário vê recompensas.

A Solana é o ponto de partida porque a liquidação já mora lá. Estender para
outros protocolos é uma questão posterior, e uma questão honesta: acrescenta
risco operacional antes de acrescentar receita.

A divisão está construída e é imposta pelo cofre. O staking da tesouraria é um
modelo declarado, não uma operação, e hoje não há receita.

---

## 9. Em que o usuário é pago

Como a liquidação identifica uma campanha pelo mint, pagar em ativos diferentes
não é um sistema a mais — é outra campanha. Hoje existem oito campanhas na
devnet, cada uma com o próprio mint e o próprio cofre.

A intenção é deixar o usuário escolher: **$CLAIM**, quando as reservas cobrirem,
ou **o ativo que a tesouraria de fato colocou em staking para ganhar a
recompensa**. Quem quer exposição à rede fica com $CLAIM. Quem quer algo líquido
fica com o ativo em staking.

A escolha está projetada, não construída. É citada aqui porque molda a camada de
liquidação que está construída, e porque um documento que a omitisse estaria
descrevendo meio sistema.

---

## 10. Sentinel

Tudo o que paga por cliques atrai scripts. O Sentinel observa o ritmo dos
claims, o agrupamento de endereços e o comportamento por IP, e pontua as contas
que parecem automatizadas.

É um filtro, não um portão. Os limites que seguram de verdade — a cota, a curva
de dificuldade, o teto por IP e, na Solana, a checagem de reserva e o bit que
cada folha tem na sua raiz — são aritmética, e valem quer um modelo classifique
certo ou não. O Sentinel alivia a carga sobre esses limites; não é ele que os
torna seguros.

---

## 11. Aplicações

A testnet em [faucetchain.com.br](https://www.faucetchain.com.br) é um site só,
com várias aplicações atrás do botão *Dapps*. Elas estão listadas aqui com a
situação de cada uma, porque três dos seis cartões daquela tela são anúncios e
não software.

| Aplicação | O que faz | Situação |
| --- | --- | --- |
| **FaucetHub** | O registro das torneiras conectadas, o que cada uma tem em caução contra o que deve aos usuários, e o console onde o operador administra a chave | No ar |
| **CyberDrip Terminal** | A torneira da própria rede: uma página de claim com missões e ranking. Usa o mesmo caminho de microclaim de um parceiro, com Proof of Claim no navegador no lugar da chave de API | No ar |
| **Connect Your Faucet** | Onde o operador começa: o registro e os passos de integração da seção 12 | No ar |
| **FaucetSwap DEX** | Uma corretora nativa | Só o cartão. Não construída |
| **ClaimNFTs** | Um marketplace de colecionáveis | Só o cartão. Não construído |
| **Retro Drip** | Uma segunda torneira, em torno de jogos de fliperama | Planejada. Não construída |

Em volta delas ficam as telas que leem o sistema e não acrescentam nada a ele: o
explorador de blocos, o livro de liquidação lido da Solana, a página onde o
usuário vincula a carteira e saca, o cofre para travar $CLAIM, o hub de nós e o
Sentinel. Uma aplicação vive fora do site, a faucethunter.net, a torneira piloto
da seção 13.

**O que é uma aplicação aqui** é mais estreito do que a palavra sugere. Não há
contratos implantados por usuários na appchain. Uma aplicação é um site que
chama a API com uma chave de torneira, e cujos usuários têm saldos que a rede
contabiliza. Ela pode creditar um claim; deixar o usuário gastar um saldo na
loja dela, com a assinatura desse usuário e uma chave de idempotência para que
uma nova tentativa nunca cobre duas vezes; estornar pela chave da compra; e
receber webhooks assinados quando um saque liquida ou falha e quando a reserva
dela fica baixa. Tudo o que precisa de custódia é uma campanha na Solana, não
uma aplicação.

**Uma nota de vocabulário.** Dentro da interface, "L1" quer dizer a appchain e
"L2" quer dizer uma torneira rodando sobre ela. Nenhuma das duas é a Solana.
Este documento evita os dois termos por isso, e a interface ainda não acompanhou.

---

## 12. Manual para desenvolvedores

Esta seção basta para construir sobre a rede. A referência completa, com
exemplos em quatro linguagens, é o
[`FaucetHub_Integration_Guide.md`](FaucetHub_Integration_Guide.md), e a lista
viva de rotas está em `/docs` na testnet. A URL base é
`https://www.faucetchain.com.br`: uma testnet pública que liquida na devnet da
Solana. Diga isso aos seus usuários.

### De quem é a requisição

| Credencial | O que prova | Usada para |
| --- | --- | --- |
| `X-Api-Key` | qual torneira está chamando | creditar um claim, um gasto na loja, um estorno |
| Assinatura da carteira ou `X-Session-Token` | qual usuário está agindo | vincular carteira, sacar, trocar a chave |
| `X-Operator-Token` | o operador da rede | registrar uma campanha, seu orçamento e suas torneiras; fechar um lote |
| Nenhuma | nada | saldos, histórico, o livro, provas, prova de reserva |

Uma rota sem credencial ainda responde a partir do livro real. É de propósito: o
que esta rede afirma pode ser conferido de fora dela.

### Se você opera uma torneira

Registre uma vez e guarde a chave como segredo no seu servidor. A própria carteira assina o cadastro (EIP-191), porque a chave paga do saldo dela. O caminho mais simples é a tela Conectar torneira. À mão, assine a frase que começa com `FaucetChain: register this wallet as a faucet` (montada por `faucet_register_message`, em settlement.py) e envie `signature` e `sig_timestamp`.

```
curl -X POST https://www.faucetchain.com.br/api/faucethub/register \
  -H "Content-Type: application/json" \
  -d '{"name":"My Faucet","wallet_address":"0x...","site_url":"https://myfaucet.example",
       "signature":"0x...","sig_timestamp":1789618329}'
```

Depois, uma chamada por claim, do seu servidor, depois do seu próprio commit,
com timeout curto e dentro do próprio tratamento de erro.

```
curl -m 4 -X POST https://www.faucetchain.com.br/api/faucethub/microclaim \
  -H "X-Api-Key: $FAUCETCHAIN_KEY" -H "Content-Type: application/json" \
  -d '{"user_wallet":"<endereço Solana>","amount":1.0}'
```

Envie `"campaigns": false` para um clique que deve pagar $CLAIM sem tocar no
orçamento de nenhum patrocinador, ou `"campaign_id": n` para um clique que paga
uma campanha e nenhum $CLAIM. Não enviar nenhum dos dois é o caso normal.

Ler o saldo de um usuário não exige chave:

```
curl https://www.faucetchain.com.br/api/faucethub/microclaim/balance/<endereço>
```

O que quebra integrações de verdade, aprendido quebrando a nossa:

- **Chame do seu servidor, não do navegador.** A chave nunca pode chegar a um
  navegador, e a API só aceita requisições de outras origens a partir de uma
  lista de permissão. Um preflight bloqueado parece, para o JavaScript,
  exatamente com o servidor fora do ar.
- **Usuário sem carteira Solana vinculada não consegue sacar.** Peça a carteira
  antes do primeiro clique.
- **`campaigns` vazio não é erro.** Leia `campaigns_skipped` e mostre o motivo
  ao patrocinador.
- **`429` é o intervalo entre claims, `402` é a sua caução, `401` é a sua
  chave.** Mostre o texto de `detail` que a API devolve; ele diz o que fazer.
- **Derrube-nos de propósito antes de entrar no ar.** Se a sua torneira para de
  pagar quando esta para, a integração está errada.

### Se você constrói o lado do usuário

Um saque são três passos, e nenhum exige que o usuário tenha SOL.

- `POST /api/solana/link` liga a conta a uma carteira Solana. Exige uma
  assinatura dessa carteira; só o endereço não basta.
- `GET /api/solana/proof/{address}` devolve uma prova para cada lote em que o
  usuário está.
- `POST /api/solana/relay/prepare` devolve a transação, o usuário assina, e
  `POST /api/solana/relay/submit` faz o relayer assinar como pagador da taxa e
  enviar. O relayer só assina a transação que ele mesmo montou.

Nada obriga o usuário a passar pelo relayer. Qualquer carteira com SOL pode
chamar `claim_reward` direto no programa, e a folha que ela precisa reproduzir é
pública:

```
folha = keccak256(destinatário (32 bytes) || valor (u64 LE) || índice (u32 LE))
pai   = keccak256(esquerda || direita), o lado dado pelo bit do índice
```

[`settlement.py`](settlement.py) é a implementação de referência, e executá-lo
roda as próprias checagens. As provas têm limite de 120 requisições por hora por
endereço IP, e os saques pelo relayer, de 12 por hora por conta.

### Se você patrocina uma campanha

Abra a campanha na Solana com `create_campaign`, indicando um mint SPL clássico,
e mova o orçamento para o cofre dela com `fund_campaign`. O operador então
registra a campanha na appchain, que pergunta à cadeia se o mint existe, e grava
o orçamento: o total, o teto mensal, uma data final opcional, o mínimo de saque,
e se ela tem lastro agora ou é diferida. Por fim, inscreve as torneiras em que a
campanha quer aparecer. Hoje o registro é revisado e feito pelo operador; não há
autoatendimento. O que nenhuma raiz publicada prometeu pode ser retirado com
`withdraw_surplus`, e uma campanha que já pagou tudo pode ser encerrada com
`close_campaign`.

### Como nos conferir

| Rota | O que responde |
| --- | --- |
| `GET /api/solana/ledger/{campaign_id}` | O que a Solana diz que a campanha tem, comprometeu e pagou |
| `GET /api/solana/batches` | Cada lote, sua raiz e seu total |
| `GET /api/solana/relayer` | Quanto o subsídio já custou e quantas carteiras novas ainda cobre |
| `GET /api/faucethub/proof-of-reserve` | O que cada torneira tem em caução contra o que deve |
| `GET /api/faucethub/microclaim/history/{address}` | Cada evento por trás de um saldo |

[`verify_published_roots.py`](verify_published_roots.py) conta as raízes pelas
contas na cadeia e sai com código diferente de zero quando o banco afirma mais.

### Rodando você mesmo

```
pip install fastapi uvicorn eth-account eth-hash pycryptodome solders requests
python api_server.py          # a appchain e sua API, em :8000, docs em /docs
npm install && npm run dev    # o explorador
cd faucetchain && cargo test -p faucetchain   # o programa, de ponta a ponta no LiteSVM
```

O [`README.md`](README.md) traz o pagamento completo contra um validador local.
Para um agente de código com IA, [`skills/faucetchain/`](skills/faucetchain/)
carrega a mesma integração como skill, com um `check.py` que confere as
promessas dela contra a API no ar.

---

## 13. O que existe e o que não existe

A distinção importa mais do que o roadmap, então vem primeiro.

**Funcionando e coberto por testes**

- Proof of Claim com dificuldade crescente, a cota horária e o teto de carteiras por IP
- O programa na Solana: campanhas, financiamento, publicação de raiz com a
  checagem de reserva, saque com prova de Merkle, um bit por folha contra
  repetição, devolução de excedente, encerramento de campanha
- O relayer: um usuário com zero SOL saca; o relayer só assina uma transação que
  ele mesmo montou e conferiu byte a byte, e recusa cinco tentativas distintas
  de adulteração. Ele reporta o próprio gasto e dispara um alarme quando o saldo
  deixa de cobrir novos destinatários
- Vincular uma carteira Solana, o que exige uma assinatura dessa carteira, não
  apenas o endereço
- Um livro de liquidação lido da Solana, não do sequenciador
- O fluxo inteiro de ponta a ponta contra um programa em execução, nada simulado
- Autenticação por sessão para contas custodiais. Saber o endereço bastava para
  gastar a partir dele e para redirecionar onde suas recompensas são pagas; não
  basta mais, e não há retorno ao modo só-endereço
- Limites de taxa no relayer e no endpoint de prova
- Registro de campanha que pergunta à cadeia se o mint existe, e campanha
  aposentada que não consegue mais pagar
- Emissão por pool fixo para os nós e para o $CLAIM travado, contada no teto

**Na devnet, lido da cadeia em 9 de novembro de 2026**

| | |
| --- | --- |
| Testnet no ar | [faucetchain.com.br](https://www.faucetchain.com.br) |
| Programa | [`64LW8DZcrttzaZ5RTTxAytfCGdb3QvDeTq5pUY7WBqSm`](https://explorer.solana.com/address/64LW8DZcrttzaZ5RTTxAytfCGdb3QvDeTq5pUY7WBqSm?cluster=devnet) |
| Raízes de Merkle na cadeia | 14, em 8 campanhas |
| Lotes de liquidação montados | 29 |
| Saques pagos pelo relayer | 8, para 3 carteiras recebendo um token pela primeira vez |
| Recolhido pelos usuários | 3.135,993769 FHR e 801,896613 FWLT |
| Gasto do relayer | 5.145.320 lamports, dos quais 4.465.320 são aluguel |

Os outros quinze lotes nunca vão pagar, e isso é dito aqui em vez de ficar para
ser descoberto. Pertencem a campanhas registradas contra mints que nunca
existiram na cadeia, da época em que o registro só conferia se o endereço estava
bem formado. Essas campanhas foram aposentadas; os saldos creditados nelas não
têm cofre nenhum por trás.

As raízes são contadas pela conta que cada uma cria, não pelas linhas do nosso
banco: [`verify_published_roots.py`](verify_published_roots.py) termina com erro
quando o banco afirma mais do que a cadeia guarda. O livro de cada campanha pode
ser lido sem login, em `/api/solana/ledger/{campaign_id}`.

**Rodando fora de um teste, e como isso é pequeno**

Uma torneira está conectada em produção, e ela é nossa. A faucethunter.net foi
construída pela mesma pessoa que escreveu esta cadeia: é um piloto, não um
terceiro que escolheu integrar, e nenhuma torneira externa integrou ainda.
Construímos os dois lados porque ninguém conecta uma camada de liquidação que
nunca liquidou nada. Converter torneiras que não são nossas é o trabalho pela
frente, e é a medida honesta de se isto funciona.

Dito isso: a faucethunter.net abriu para testes no início de setembro de 2026.
No início de outubro tinha **cinco usuários registrados** e havia pago **mais de
75 claims** a eles. Ela envia cada claim a esta cadeia por uma única chamada
HTTP, feita depois do próprio commit.

Duas coisas precisam ser ditas sobre esses 75, nesta ordem.

**Foram pagos pela torneira, não por nós.** A FaucetHunter paga seus usuários
pela FaucetPay, o trilho dela; nossa integração com a FaucetPay prova uma
identidade e não move dinheiro. Os 75, portanto, são evidência de que um
operador real mantém uma torneira real e paga de verdade — não de que a
FaucetChain distribuiu alguma coisa. Contá-los como nossos seria a afirmação
mais fácil de derrubar neste documento.

**Cinco usuários é pouco, e o número é o ponto.** O que ele demonstra é o custo
de integração: uma torneira em funcionamento adicionou esta cadeia com uma
chamada, manteve os próprios pagamentos, manteve a custódia do próprio dinheiro
e continua no ar se nós cairmos (`test_partner_survives_outage.py`). Esse
argumento não precisa de escala para ser verdadeiro, e escala não o tornaria
mais verdadeiro.

O que isto ainda não mostra é demanda de alguém de fora da equipe. Nenhum
operador de torneira além deste pediu por isso. Esse é o estado honesto, e é o
próximo marco, não uma lacuna do projeto.

**Projetado, não construído**

- Staking da tesouraria como operação automatizada — hoje é um modelo declarado
- A escolha de pagamento entre $CLAIM e o ativo em staking
- Um SDK público para torneiras parceiras
- Expiração de recompensas que ninguém nunca reivindica
- A alocação do $CLAIM e o cronograma de emissão depois do teto (seção 4)
- A corretora, o marketplace de colecionáveis e a segunda torneira listados na
  seção 11

**Limites conhecidos, declarados porque são reais**

- Um único sequenciador fecha os lotes, e hoje faz isso à mão. Ele não consegue
  roubar — o programa impede — mas consegue travar.
- Os nós são pagos por tempo no ar, não por trabalho. A eleição do selador
  decide quem sela um bloco de claims; ainda não decide quem fecha um lote de
  liquidação nem quem publica a raiz, que é a única coisa que carrega valor.
- A autoridade de upgrade do programa é uma única chave, com a equipe. Quem a
  tem pode substituir o código implantado, inclusive as checagens que protegem o
  cofre. Ela vai para um multisig ou é revogada antes de haver valor real
  envolvido.
- A árvore de Merkle não tem separação de domínio entre folha e nó interno. Não
  é explorável, porque o programa calcula a folha em vez de aceitá-la, mas a
  segurança mora nessa única instrução. A correção muda todas as raízes, então
  pertence à migração para a mainnet.
- Os parâmetros de distribuição são deliberadamente generosos para uma
  demonstração em devnet e estão errados para dinheiro real.
  [`BEFORE_MAINNET.md`](BEFORE_MAINNET.md) lista cada um.

---

## 14. Roadmap

**Feito** — Proof of Claim e a economia horária; a appchain, sua API e o
explorer; anti-Sybil; o programa de liquidação na Solana com cofres, raízes,
provas, proteção contra repetição e o relayer; o livro lido da cadeia; a
implantação na devnet e uma testnet pública; uma torneira piloto cujos cliques
chegam a uma carteira; autenticação por sessão para contas custodiais; limites
de taxa no relayer e no endpoint de prova; emissão por pool fixo.

**A seguir** — um segundo operador de torneira, de fora da equipe; um SDK para
parceiros; lotes fechados sem a mão de um operador.

**Antes da mainnet** — tudo o que está em
[`BEFORE_MAINNET.md`](BEFORE_MAINNET.md); a alocação e o cronograma de emissão;
a autoridade de upgrade fora de uma chave única; uma revisão independente do
programa na Solana.

**Depois disso** — staking da tesouraria como operação, não como modelo; a
escolha de pagamento; expiração de recompensas não reivindicadas; mais de um
sequenciador.

**Mais adiante** — staking além da Solana; governança sobre os parâmetros da
tesouraria; abrir o registro de torneiras sem revisão.

As datas estão ausentes de propósito. A versão anterior deste documento marcava
como concluídos contratos Solidity que nunca foram implantados, e é exatamente
esse erro que esta seção existe para evitar.

---

## 15. O que era verdade antes e não é mais

A FaucetChain começou como uma única appchain EVM com contratos Solidity. Esses
contratos estão arquivados em [`legacy/evm/`](legacy/evm/); compilam, o backend
nunca os chamou, e nunca foram implantados numa rede pública. As notas daquele
período estão em [`legacy/docs/`](legacy/docs/).

O documento anterior descrevia aquele desenho EVM como a arquitetura e listava
uma ponte para a Ethereum como plano. A liquidação agora é na Solana, e não há
ponte: valor não atravessa fronteira de cadeia, só uma raiz de 32 bytes.

Uma segunda correção, de outubro e sobre os números deste próprio projeto. O
banco do sequenciador registrava dezenove raízes publicadas. Existiam cinco.
Catorze lotes carregavam a assinatura de uma transação que nunca foi enviada, e
toda tela e todo documento que citava a contagem a repetia.

Não foi perguntar à Solana pela transação que resolveu: a devnet apaga o
histórico de transações, então uma assinatura que não retorna nada não prova
nada para lado nenhum. O que resolve é a conta. Publicar uma raiz cria uma, e
contas não são apagadas. As catorze raízes da seção 13 são contadas assim.

Uma terceira, também de outubro. O teto de supply era um rótulo, não um teto:
travar $CLAIM pagava uma taxa por posição, o rendimento era emitido no
destravamento, e nada o contava contra os 99.000.000. Não era preciso exploit,
só o uso previsto, com juros compostos. O staking agora paga de um pool horário
fixo, contado como qualquer outra emissão, e o que havia sido pago antes foi
somado à contagem.

Uma quarta, menor. A versão 2.1 dizia que um saque cria uma conta de recibo por
folha. O programa já tinha passado para um bit por folha no bitmap da raiz, e a
seção 5 agora diz isso. A mesma versão listava mints Token-2022 como risco em
aberto quando o programa já os recusava.

O documento registra essas correções pelo mesmo motivo que registra os contratos
Solidity: um número que ninguém conferiu é o modo de falha que este desenho
inteiro existe para eliminar, e vale dizer em voz alta que aconteceu aqui
também.

[`PRIOR_WORK.md`](PRIOR_WORK.md) registra com precisão o que é anterior ao
hackathon Crypto World's Fair e o que foi construído durante ele.
[`ARCHITECTURE.md`](ARCHITECTURE.md) é o documento de trabalho oficial e é
atualizado sempre que a infraestrutura muda; onde ele e este documento
divergirem, é ele que está atualizado.

---

## 16. Conclusão

Descrevemos um modo de pagar valores pequenos demais para uma cadeia sem pedir
que alguém confie num livro privado. Os claims são registrados onde uma ação não
custa nada, cadenciados por uma prova de trabalho e por uma cota horária. A
custódia nunca sai da Solana: um cofre que nenhuma chave controla, uma raiz que
o programa recusa quando o cofre não cobre, e uma folha que paga uma única vez,
à chave a partir da qual foi calculada. Uma torneira entra com uma chamada que
pode falhar, e um usuário recebe sem ter SOL.

O que o desenho ainda não tem é aquilo que nenhum desenho fornece: um operador
de fora da equipe que o tenha escolhido. Todo número neste documento é pequeno,
e cada um pode ser lido numa cadeia pública por quem não acredita em nós. Essa é
a propriedade que o sistema existe para oferecer, e o padrão pelo qual este
documento pede para ser julgado.

---

## 17. O que este documento não é

Não é oferta nem solicitação para comprar, vender ou manter coisa alguma. O
$CLAIM e todos os tokens de campanha citados aqui são tokens de teste numa rede
de teste, sem mercado e sem preço. Nada neste documento promete retorno,
listagem, data de mainnet ou alocação. Ele descreve o software como estava na
data do topo, e o repositório em
[github.com/Zarsea/faucetchain](https://github.com/Zarsea/faucetchain) é o único
endereço dele.

---

## Referências

- [1] S. Nakamoto, "Bitcoin: A Peer-to-Peer Electronic Cash System", 2008.
- [2] R. C. Merkle, "Protocols for Public Key Cryptosystems", Proc. 1980 IEEE
  Symposium on Security and Privacy, 1980.
- [3] A. Back, "Hashcash: A Denial of Service Counter-Measure", 2002.
- [4] A. Yakovenko, "Solana: A New Architecture for a High Performance
  Blockchain", 2018.
