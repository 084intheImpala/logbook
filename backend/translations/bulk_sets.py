"""Catalogue → Bulk sets (backend/bulk_sets.py, routers/bulk_sets.py) and membranes (backend/membranes.py)."""
PT = {
    # The list
    "Bulk sets": "Conjuntos bulk",
    "Boxes of bulk pieces: what each set is, how many pieces are still in the box for the group, and who took the others.":
        "Caixas de peças bulk: o que é cada conjunto, quantas peças ainda estão na caixa para o grupo e quem levou as outras.",
    "Add bulk set": "Adicionar conjunto bulk",
    "In the box": "Na caixa",
    "Taken out": "Retiradas",
    "of {n}": "de {n}",
    "No bulk sets yet. Add a box of bulk pieces to keep count of what is left in it.":
        "Ainda não há conjuntos bulk. Adicione uma caixa de peças bulk para saber quantas restam.",
    "Add the first bulk set": "Adicionar o primeiro conjunto bulk",
    # A set's page
    "New bulk set": "Novo conjunto bulk",
    "Only its team, whoever added it, or an admin can edit it.":
        "Só a sua equipa, quem o adicionou ou um administrador o podem editar.",
    "A box of bulk pieces: its code as written on the box, what they are, and how many it came with. Pieces taken out of it become samples named after the set (e.g. LN-24-03-1).":
        "Uma caixa de peças bulk: o código tal como está escrito na caixa, o que são e quantas vieram. As peças retiradas tornam-se amostras com o nome do conjunto (p. ex. LN-24-03-1).",
    "Inventory": "Inventário",
    "belonging to {team}": "pertencentes a {team}",
    "({n} of them used and put back)": "({n} delas usadas e devolvidas)",
    "Take out (unused pieces)": "Retirar (peças por usar)",
    "{n} unused": "{n} por usar",
    "Keep in {team}": "Manter em {team}",
    "Or take used pieces back out": "Ou retirar de novo peças usadas",
    "Take out of the box": "Retirar da caixa",
    "Each piece becomes a bulk sample with its own timeline, owned by the person chosen. A piece can go back in the box from its page: if nothing was recorded on it, it is deleted and its number is free again; otherwise it stays in the logbook.":
        "Cada peça torna-se uma amostra bulk com a sua própria cronologia, da pessoa escolhida. Uma peça pode voltar à caixa a partir da sua página: se nada foi registado nela, é apagada e o seu número fica livre; caso contrário, fica no logbook.",
    "Only the {team} team can take pieces out of this box.": "Só a equipa {team} pode retirar peças desta caixa.",
    "Out of the box": "Fora da caixa",
    "Used and put back": "Usadas e devolvidas",
    "History": "Historial",
    "Implanted": "Implantada",
    "Membranes put on": "Membranas colocadas em",
    "The set": "O conjunto",
    "e.g. LN-24-03": "p. ex. LN-24-03",
    "Pieces were taken out already: the code can't change.": "Já foram retiradas peças: o código não pode mudar.",
    "As written on the box. Pieces are named after it.": "Tal como está escrito na caixa. As peças recebem o nome dele.",
    "e.g. LiNbO3, Ga2O3": "p. ex. LiNbO3, Ga2O3",
    "Pieces it came with": "Peças com que veio",
    "The pieces in the box are theirs; its members take them out.":
        "As peças na caixa são da equipa; os seus membros retiram-nas.",
    "Size of a piece": "Tamanho de uma peça",
    "e.g. 10×10 mm": "p. ex. 10×10 mm",
    "Received on": "Recebido em",
    "Delete this bulk set from the catalogue?": "Apagar este conjunto bulk do catálogo?",
    "Delete bulk set": "Apagar conjunto bulk",
    "Bulk set {code} saved.": "Conjunto bulk {code} guardado.",
    "Bulk set {code} deleted.": "Conjunto bulk {code} apagado.",
    "Taken out of the box: {codes}.": "Retiradas da caixa: {codes}.",
    "{code} is back in the box; nothing was recorded on it, so it was deleted.":
        "{code} voltou à caixa; nada foi registado nela, por isso foi apagada.",
    "{code} is back in the box, kept in the logbook with its history.":
        "{code} voltou à caixa e fica no logbook com o seu historial.",
    # Rules (backend/bulk_sets.py)
    "The code must be 1 to 20 capital letters, digits or dashes (e.g. LN-24-03).":
        "O código tem de ter 1 a 20 maiúsculas, algarismos ou hífenes (p. ex. LN-24-03).",
    "{code} looks like the start of a sample ID; choose another code.":
        "{code} parece o início de um ID de amostra; escolha outro código.",
    "The code {code} is already another bulk set's.": "O código {code} já é de outro conjunto bulk.",
    "The code {code} is a partner project's code; choose another.":
        "O código {code} é o de um projeto parceiro; escolha outro.",
    "The code {code} is a team's prefix; choose another.": "O código {code} é o prefixo de uma equipa; escolha outro.",
    "Sample {sample} already starts with {code}; choose another code.":
        "A amostra {sample} já começa por {code}; escolha outro código.",
    "Take between 1 and {n} pieces at a time.": "Retire entre 1 e {n} peças de cada vez.",
    "Only {n} unused pieces are in the box.": "Só há {n} peças por usar na caixa.",
    "Say how many pieces to take out, or which ones.": "Diga quantas peças retirar, ou quais.",
    "This set has no team to keep the pieces.": "Este conjunto não tem uma equipa que fique com as peças.",
    "{sample} isn't a piece out of a bulk set's box.": "{sample} não é uma peça retirada da caixa de um conjunto bulk.",
    "Only the {team} team can put pieces back in this box.": "Só a equipa {team} pode devolver peças a esta caixa.",
    "{sample} was cut into pieces: it can't go back in the box.":
        "{sample} foi cortada em pedaços: não pode voltar à caixa.",
    "Pieces were taken out of this set already: its code can't change.":
        "Já foram retiradas peças deste conjunto: o seu código não pode mudar.",
    "Say what the material is.": "Diga qual é o material.",
    "Say how many pieces the set came with.": "Diga com quantas peças veio o conjunto.",
    "{n} pieces are already out of the box (or were used): the set had at least that many.":
        "Já há {n} peças fora da caixa (ou usadas): o conjunto tinha pelo menos essas.",
    "Can't delete {code}: {n} of its pieces are in the logbook.":
        "Não é possível apagar {code}: {n} das suas peças estão no logbook.",
    # On a sample's page
    "Bulk set": "Conjunto bulk",
    "back in the box": "de volta à caixa",
    "Put back in the box": "Devolver à caixa",
    "Put {sample} back in the box? It was used, so it stays in the logbook, owned by {team}, and can be taken out again.":
        "Devolver {sample} à caixa? Foi usada, por isso fica no logbook, da equipa {team}, e pode ser retirada de novo.",
    "Put {sample} back in the box? Nothing was recorded on it, so it is deleted and its number is free again.":
        "Devolver {sample} à caixa? Nada foi registado nela, por isso é apagada e o seu número fica livre.",
    "Membranes": "Membranas",
    "Membranes from:": "Membranas de:",
    "a deleted sample": "uma amostra apagada",
    "membrane from {pieces}": "membrana de {pieces}",
    "membrane": "membrana",
    # Add membranes
    "Add membranes": "Adicionar membranas",
    "Add membranes to {sample}": "Adicionar membranas a {sample}",
    "Membranes lifted off implanted bulk pieces and put on this sample. Name the pieces they came from and how many from each: the film stack gets a membrane layer, and each piece's page lists where its membranes went.":
        "Membranas destacadas de peças bulk implantadas e colocadas nesta amostra. Indique as peças de onde vieram e quantas de cada: a pilha de filmes ganha uma camada de membrana e a página de cada peça mostra para onde foram as suas membranas.",
    "From which pieces, and how many from each": "De que peças, e quantas de cada",
    "not implanted": "não implantada",
    "There are no bulk samples you can see. Take pieces out of a bulk set's box (Catalogue → Bulk sets) first.":
        "Não há amostras bulk que possa ver. Retire primeiro peças da caixa de um conjunto bulk (Catálogo → Conjuntos bulk).",
    "Membrane thickness": "Espessura da membrana",
    "Say which piece the membranes came from, and how many.": "Diga de que peça vieram as membranas, e quantas.",
    "At most {n} membranes from one piece.": "No máximo {n} membranas de uma peça.",
    "The membranes must come from a bulk sample you can see.": "As membranas têm de vir de uma amostra bulk que possa ver.",
    # Activity log
    "Bulk set deleted": "Conjunto bulk apagado",
    "Pieces taken out of a bulk set's box": "Peças retiradas da caixa de um conjunto bulk",
    "Piece put back in a bulk set's box": "Peça devolvida à caixa de um conjunto bulk",
    "Sample linked to a bulk set as one of its pieces": "Amostra ligada a um conjunto bulk como uma das suas peças",
    "Sample no longer a piece of a bulk set": "Amostra deixou de ser peça de um conjunto bulk",
    "A piece already in the logbook?": "Uma peça que já está no logbook?",
    "Sample ID": "ID da amostra",
    "Piece number": "Número da peça",
    "lowest free": "o mais baixo livre",
    "Link to this set": "Ligar a este conjunto",
    "A bulk sample recorded before this set was added: it becomes one of the set's pieces, out of the box, and keeps its ID, owner and history. It comes off the missing pieces (or, with none missing, the unused ones).": "Uma amostra bulk registada antes de este conjunto ser adicionado: passa a ser uma das peças do conjunto, fora da caixa, e mantém o seu ID, dono e histórico. Sai das peças em falta (ou, sem nenhuma em falta, das por usar).",
    "in the box": "na caixa",
    "{n} delivered": "{n} entregues",
    "{n} out as samples": "{n} fora, como amostras",
    "{n} missing": "{n} em falta",
    "A piece you can't place?": "Uma peça que não sabe de onde é?",
    "A bulk piece whose box or set isn't known: say what you know about it and see which bulk sets it could be from, including sets with no piece left in the box. If none fits, it becomes a bulk sample of the team, tracked from now on.": "Uma peça bulk de que não se sabe a caixa ou o conjunto: diga o que sabe sobre ela e veja de que conjuntos bulk pode ser, incluindo conjuntos sem peças na caixa. Se nenhum servir, passa a ser uma amostra bulk da equipa, acompanhada a partir de agora.",
    "Material / dopant": "Material / dopante",
    "e.g. Fe, Sn, undoped": "p. ex. Fe, Sn, undoped",
    "e.g. (010)": "p. ex. (010)",
    "Thickness (µm)": "Espessura (µm)",
    "Written on it or its box": "Escrito nela ou na sua caixa",
    "even if faded or partly read": "mesmo que apagado ou lido só em parte",
    "Find sets": "Procurar conjuntos",
    "doping not known": "dopagem desconhecida",
    "orientation not known": "orientação desconhecida",
    "Sets it could be from": "Conjuntos de onde pode ser",
    "Set": "Conjunto",
    "Matches": "Coincide em",
    "Record it as a piece of {code}?": "Registar como uma peça de {code}?",
    "It's a piece of this set": "É uma peça deste conjunto",
    "“It's a piece of this set” records it as one of the set's pieces, kept by its team: it comes off the missing pieces if there are any.": "“É uma peça deste conjunto” regista-a como uma das peças do conjunto, da sua equipa: sai das peças em falta, se houver.",
    "No bulk set fits what you said.": "Nenhum conjunto bulk corresponde ao que disse.",
    "None of these?": "Nenhum destes?",
    "Add it as a bulk sample of the {team} team, tagged “{tag}”, with what you said in its description. It is tracked from now on: add its implantations and membranes on its page, in date order.": "Adicione-a como amostra bulk da equipa {team}, com a etiqueta “{tag}” e o que disse na descrição. Passa a ser acompanhada a partir de agora: acrescente as implantações e membranas na sua página, por ordem de data.",
    "Add it as a {team} sample": "Adicionar como amostra da {team}",
    "Recorded as {code}, a piece of {set}: add what was done to it on its page.": "Registada como {code}, uma peça de {set}: acrescente o que lhe foi feito na sua página.",
    "Added {code} for the {team} team, tagged “{tag}”: add what was done to it on its page.": "Adicionada {code} da equipa {team}, com a etiqueta “{tag}”: acrescente o que lhe foi feito na sua página.",
    "Bulk set not known: none fitted what was known about it.": "Conjunto bulk desconhecido: nenhum correspondia ao que se sabia dela.",
    "delivered: ? (not known)": "entregues: ? (não se sabe)",
    "Known (from a delivery sheet)": "Conhecido (de uma folha de entrega)",
    "Not known: give the pieces seen; the pages show it as “of ?”.": "Não se sabe: indique as peças vistas; as páginas mostram “de ?”.",
    "Missing pieces": "Peças em falta",
    "Delivered, but neither in the box nor in the logbook (lost, or taken without being recorded). They don't count as in the box.": "Entregues, mas nem na caixa nem no logbook (perdidas, ou levadas sem registo). Não contam como estando na caixa.",
    "Missing pieces: from 0 to {n} (the pieces it came with, less those in the logbook).": "Peças em falta: de 0 a {n} (as peças com que veio, menos as que estão no logbook).",
    "linked": "ligada",
    "Stored in": "Guardado em",
    "where in it, e.g. sleeve 010": "onde, lá dentro, p. ex. bolsa 010",
    "Where the pieces are kept, so they are easy to find. Places are listed on Catalogue → Manifestos.":
        "Onde as peças estão guardadas, para serem fáceis de encontrar. Os sítios estão em Catálogo → Manifestos.",
    "The set is stored in: {place}": "O conjunto está guardado em: {place}",
    "Unlink": "Desligar",
    "Unlink {sample} from this set? The sample stays as it is.": "Desligar {sample} deste conjunto? A amostra fica como está.",
    "No sample {sample}.": "Não há amostra {sample}.",
    "{sample} is now piece {n} of {code}.": "{sample} é agora a peça {n} de {code}.",
    "{sample} is no longer a piece of {code}.": "{sample} deixou de ser peça de {code}.",
    "Only the {team} team can add pieces to this set.": "Só a equipa {team} pode adicionar peças a este conjunto.",
    "Only the {team} team can change this set's pieces.": "Só a equipa {team} pode alterar as peças deste conjunto.",
    "{sample} is already a piece of {code}.": "{sample} já é uma peça de {code}.",
    "Only a bulk sample can be a piece of a bulk set.": "Só uma amostra bulk pode ser peça de um conjunto bulk.",
    "{sample} was cut from another sample: link that one instead.": "{sample} foi cortada de outra amostra: ligue essa.",
    "No unused piece is left in the box: raise the number of pieces the set came with first.": "Não há peças por usar na caixa: aumente primeiro o número de peças com que o conjunto veio.",
    "The piece number goes from 1 to {n}.": "O número da peça vai de 1 a {n}.",
    "Piece {n} of {code} is already in the logbook.": "A peça {n} de {code} já está no logbook.",
    "{sample} isn't a sample linked to a bulk set.": "{sample} não é uma amostra ligada a um conjunto bulk.",
    # Import
    'a piece of a bulk set has no "substrate": the set says what it is':
        'uma peça de um conjunto bulk não tem "substrate": o conjunto diz o que é',
    '"bulk_set" is {example} or just the set\'s code': '"bulk_set" é {example} ou só o código do conjunto',
    'only a bulk sample can be a piece of a bulk set ("sample_type": "bulk")':
        'só uma amostra bulk pode ser peça de um conjunto bulk ("sample_type": "bulk")',
    "no box {code} (add it first under its substrate, Catalogue → Substrates)":
        "não há a caixa {code} (adicione-a primeiro no seu substrato, Catálogo → Substratos)",
    "only the {team} team can take pieces out of bulk set {code}":
        "só a equipa {team} pode retirar peças do conjunto bulk {code}",
    '"piece" must be a number from 1 to {n} (the pieces bulk set {code} came with)':
        '"piece" tem de ser um número de 1 a {n} (as peças com que veio o conjunto bulk {code})',
    "piece {n} of bulk set {code} is already in the logbook": "a peça {n} do conjunto bulk {code} já está no logbook",
    "bulk set {code} has only {n} unused pieces in the box": "o conjunto bulk {code} só tem {n} peças por usar na caixa",
    '"membranes_from": no bulk sample {code} that you can see (a piece in the file needs its "piece" number)':
        '"membranes_from": não há a amostra bulk {code} que possa ver (uma peça no ficheiro precisa do seu número "piece")',
    '"membranes_from" is only for an "{type}" step': '"membranes_from" é só para um passo "{type}"',
    'an "{type}" step needs "membranes_from": {example}': 'um passo "{type}" precisa de "membranes_from": {example}',
    # Boxes in the substrate library (Catalogue → Substrates)
    "Box": "Caixa",
    "Boxes": "Caixas",
    "New box": "Nova caixa",
    "Add box": "Adicionar caixa",
    "The box": "A caixa",
    "Delete box": "Apagar caixa",
    "Delete this box from the catalogue?": "Apagar esta caixa do catálogo?",
    "Box {code} saved.": "Caixa {code} guardada.",
    "Box {code} deleted.": "Caixa {code} apagada.",
    "In box {code}": "Na caixa {code}",
    "To be": "Para ser",
    "used as it is (bulk sample)": "usada tal como está (amostra bulk)",
    "grown on (thin-film sample)": "para crescer um filme (amostra de filme fino)",
    "Choose which substrate of the library this box holds first.":
        "Escolha primeiro que substrato da biblioteca esta caixa contém.",
    "Choose which substrate of the library this box holds first: a thin-film sample needs it.":
        "Escolha primeiro que substrato da biblioteca esta caixa contém: uma amostra de filme fino precisa dele.",
    "{name} hasn't set their initials yet, so their samples can't get an ID.":
        "{name} ainda não definiu as suas iniciais, por isso as suas amostras não podem ter um ID.",
    "The team name {name} can't be used for sample IDs (it needs 2 to 6 letters or digits).":
        "O nome da equipa {name} não pode ser usado nos IDs das amostras (precisa de 2 a 6 letras ou algarismos).",
    "No such substrate in the library.": "Esse substrato não está na biblioteca.",
    "A box of substrate pieces: which substrate of the library it holds, its code as written on the box, exactly what is in it, and how many pieces it came with. A piece taken out is used as it is (a bulk sample named after the box, e.g. LN-24-03-1) or gets a film grown on it (a thin-film sample with its owner's usual ID).":
        "Uma caixa de peças de substrato: que substrato da biblioteca contém, o código tal como está escrito na caixa, o que contém exatamente e com quantas peças veio. Uma peça retirada é usada tal como está (uma amostra bulk com o nome da caixa, p. ex. LN-24-03-1) ou recebe um filme (uma amostra de filme fino com o ID habitual de quem a leva).",
    "Each piece becomes a sample with its own timeline, owned by the person chosen: a bulk sample named after the box, or, to grow a film on, a thin-film sample with their usual ID, on this box's substrate. A piece can go back in the box from its page: if nothing was recorded on it, it is deleted and its number is free again; otherwise it stays in the logbook.":
        "Cada peça torna-se uma amostra com a sua própria cronologia, da pessoa escolhida: uma amostra bulk com o nome da caixa ou, para crescer um filme, uma amostra de filme fino com o seu ID habitual, no substrato desta caixa. Uma peça pode voltar à caixa a partir da sua página: se nada foi registado nela, é apagada e o seu número fica livre; caso contrário, fica no logbook.",
    "Which substrate of the library the box holds; its pieces are on it. Not listed? Add it on the Substrates tab first.":
        "Que substrato da biblioteca a caixa contém; as suas peças ficam nele. Não está na lista? Adicione-o primeiro no separador Substratos.",
    "e.g. Ga2O3 (Fe-doped)": "p. ex. Ga2O3 (dopado com Fe)",
    "Exactly what is in the box, with its doping. Empty: the substrate's material.":
        "O que está exatamente na caixa, com a dopagem. Vazio: o material do substrato.",
    "There are no bulk samples you can see. Take pieces out of a box (Catalogue → Substrates) first.":
        "Não há amostras bulk que possa ver. Retire primeiro peças de uma caixa (Catálogo → Substratos).",
    "A piece whose box isn't known: say what you know about it and see which boxes it could be from, including boxes with no piece left in them. If none fits, it becomes a bulk sample of the team, tracked from now on.":
        "Uma peça cuja caixa não se conhece: diga o que sabe sobre ela e veja de que caixas pode ser, incluindo caixas sem peças. Se nenhuma servir, torna-se uma amostra bulk da equipa, registada a partir de agora.",
    "No box fits what you said.": "Nenhuma caixa corresponde ao que disse.",
    "The kinds of substrate that thin-film and bulk samples are on, each with its boxes of pieces: how many are left in each box, and who took the others.":
        "Os tipos de substrato em que estão as amostras de filme fino e bulk, cada um com as suas caixas de peças: quantas restam em cada caixa e quem levou as outras.",
    "Boxes not under a substrate yet": "Caixas ainda sem substrato",
    "Open a box and choose which substrate of the library it holds.":
        "Abra uma caixa e escolha que substrato da biblioteca contém.",
    "No boxes of it yet. Add one to keep count of the pieces in it.":
        "Ainda não há caixas dele. Adicione uma para saber quantas peças restam.",
    "Can't delete '{name}': it has boxes.": "Não é possível apagar '{name}': tem caixas.",
    # POLISHING (models.py), as shown on a box sheet
    "Single side": "Polida numa face",
    "Double side": "Polida nas duas faces",
    "Unpolished": "Não polida",
    "Boxes of substrates": "Caixas de substratos",
    "Filter: substrate, material, box code, place, team…": "Filtrar: substrato, material, código da caixa, sítio, equipa…",
    "Only boxes with pieces in them": "Só caixas com peças",
    "Open all": "Abrir todas",
    "Close all": "Fechar todas",
    "batch": "lote",
    "Show or hide its boxes": "Mostrar ou esconder as suas caixas",
    "{n} boxes": "{n} caixas",
    "1 box": "1 caixa",
    "{n} pieces in them": "{n} peças nelas",
    "1 piece in them": "1 peça nelas",
}
